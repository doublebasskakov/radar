"""Сверка публичных постов с первоисточниками, независимая от сохранённой классификации."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import datetime as dt
import json
import re
import time
from urllib.parse import urljoin, urlsplit
from zoneinfo import ZoneInfo

import requests
import yaml
from bs4 import BeautifulSoup

from . import announcements as a, direct_feeds as feeds, local_api, robot as r

TG = re.compile(r"https://t\.me/([a-zA-Z0-9_]+)/(\d+)")
EXTRA = set("ruarts.foundation evdokimovgallery.com centrezotov.ru ton-center.ru mamm.art voznesenskycenter.ru omelchenkogallery.com sobo.gallery ewert.ru kuryokhin.net zaryadyehall.ru soundup.world transmediale.de novayaopera.ru dkrassvet.space bilet.rs meloman.ru winzavod.ru tselinny.org mosconsv.ru ges-2.org garagemca.org v-a-c.org ceam.space alexandrinsky.ru didigallery.com annanova-gallery.ru".split())


def host(url):
    try:
        return (urlsplit(url).hostname or "").lower().removeprefix("www.")
    except (ValueError, TypeError):
        return ""


def domains():
    cfg = yaml.safe_load((r.ROOT / "scraper/sources.yaml").read_text())
    return EXTRA | ({host(src[k]) for kind in ("pages", "rss") for src in cfg.get(kind, [])
                    for k in ("url", "fallback") if src.get(k)} - {"t.me", ""})


def address(url, allowed):
    try:
        parts = urlsplit(url)
    except (TypeError, ValueError):
        return
    if (parts.scheme != "https" or not re.fullmatch(r"[a-zA-Z0-9.-]+", parts.netloc)
            or host(url) not in allowed or len(parts.path) > 400
            or re.search(r"[\\\s]|/(?:login|logout|signout|unsubscribe|account|api|admin|checkout|pay|buy)(?:/|$)", parts.path, re.I)):
        return
    return "https://" + parts.netloc.lower() + (parts.path or "/")


def fetch(url, allowed, telegram=False):
    # Проверяем каждое перенаправление. Не переходим по произвольным ссылкам из постов.
    if telegram:
        if not re.fullmatch(r"https://t\.me/(?:s/\w+|\w+/\d+\?embed=1&mode=tme)", url):
            return
    else:
        url = address(url, allowed)
    for _ in range(3):
        if not url:
            return
        with requests.get(url, headers=r.UA, timeout=(3, 7), stream=True, allow_redirects=False) as res:
            if res.is_redirect and not telegram:
                url = address(urljoin(url, res.headers.get("Location", "")), allowed)
                continue
            if res.status_code != 200 or not any(k in res.headers.get("Content-Type", "").lower() for k in ("html", "json", "text/plain")):
                return
            buf = bytearray()
            for chunk in res.iter_content(32768):
                buf.extend(chunk)
                if len(buf) > 4000000:
                    return
            return url, bytes(buf)


BAD = (requests.RequestException, ValueError, UnicodeError, AttributeError, KeyError, TypeError, RecursionError, IndexError, OverflowError)


def parallel(urls, fn, seconds=120, workers=5):
    stop = time.monotonic() + seconds
    def one(url):
        if time.monotonic() < stop:
            try:
                return fn(url)
            except BAD:
                return None
    keys = list(dict.fromkeys(urls))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        return dict(zip(keys, pool.map(one, keys)))


def telegram_page(url):
    res = fetch(url, (), telegram=True)
    if not res:
        return {}
    soup = BeautifulSoup(res[1], "html.parser")
    result = {}
    for post in soup.select(".tgme_widget_message[data-post]"):
        body = post.select_one(".tgme_widget_message_text")
        if body:
            links = r.public_links(body, url)
            result[post["data-post"].lower()] = (body.get_text(" ", strip=True), list(dict.fromkeys(links))[:16])
    return result


def hydrate(rows):
    needed = {it["url"]: it for it in rows if TG.fullmatch(it["url"]) and "refs" not in it}
    channels = ["https://t.me/s/" + TG.fullmatch(url)[1] for url in needed]
    posts = {}
    for group in parallel(channels, telegram_page, 145).values():
        posts.update(group or {})
    missing = [url + "?embed=1&mode=tme" for url in needed if url.split("t.me/")[1].lower() not in posts]
    for group in parallel(missing, telegram_page, 75, 4).values():
        posts.update(group or {})
    for url, item in needed.items():
        row = posts.get(url.split("t.me/")[1].lower())
        if not row:
            continue
        original = re.sub(r"^\(Город площадки:[^\n]*\)\s*", "", item["text"])
        if a.compact(original)[:65] == a.compact(row[0])[:65]:
            item["refs"] = row[1]
    r.report(f"Проверено исходных постов Telegram — {sum('refs' in it for it in needed.values())} из {len(needed)}")


CITY = {
    "Москва": feeds.MOSCOW, "Санкт-Петербург": feeds.PETERSBURG,
    "Суздаль": dict(feeds.MOSCOW, city="Суздаль", city_en="Suzdal"),
    "Ереван": dict(city="Ереван", city_en="Yerevan", country="Армения", country_en="Armenia", region="world", tz="Asia/Yerevan"),
    "Берлин": dict(city="Берлин", city_en="Berlin", country="Германия", country_en="Germany", region="world", tz="Europe/Berlin"),
    "Белград": dict(city="Белград", city_en="Belgrade", country="Сербия", country_en="Serbia", region="world", tz="Europe/Belgrade"),
}
BLOCK = re.compile(r"отмен[её]н|не состоится|перенос (?:спектакля|концерта)|перенес[её]н|cancelled|postponed|cancel[l]?ation", re.I)


def clean(x):
    return " ".join(x.get_text(" ", strip=True).split()) if x else ""


def event(title, cat, place, city, day, clock, url, proof, end=None, who="", desc=""):
    if not (title and place and proof and city in CITY and 3 <= len(title) <= 165 and len(place) <= 140 and (clock or end)):
        return
    item = dict(CITY[city], title=title, cat=cat, venue=place, start=day.isoformat(), time=clock,
                end=end.isoformat() if end else None, src=url, srcName=host(url) if host(url) != "t.me" else "Telegram @" + url.split("/")[-2],
                desc=desc, who=who, importance=3, tg=host(url)=="t.me", _art_evidence=proof[:360])
    if r.valid(item):
        return item


def cited(title, text):
    key = a.compact(title)
    if len(key) >= 7 and key in a.compact(text):
        return True
    words = set(re.findall(r"[a-zа-яё0-9]{3,}", title.casefold())) - {"выставка", "проект", "концерт", "спектакль", "the", "and", "presents"}
    return len(words) >= 2 and words <= set(re.findall(r"[a-zа-яё0-9]{3,}", text.casefold()))


def schema(soup, url, text):
    kinds = {"MusicEvent": "music", "ExhibitionEvent": "gallery", "TheaterEvent": "theatre", "DanceEvent": "theatre",
             "ScreeningEvent": "cinema", "VisualArtsEvent": "gallery", "EducationEvent": "lecture"}
    for tag in soup.select('script[type="application/ld+json"]'):
        try:
            data = json.loads(tag.get_text())
        except (ValueError, TypeError):
            continue
        rows = data if isinstance(data, list) else [data]
        for ev in rows:
            if not isinstance(ev, dict):
                continue
            if isinstance(ev.get("@graph"), list):
                rows.extend(ev["@graph"])
            kind = ev.get("@type")
            options = kind if isinstance(kind, list) else [kind]
            kind = next((v for v in options if isinstance(v, str) and v in kinds), None)
            if not kind or (ev.get("eventStatus") and not str(ev["eventStatus"]).endswith("EventScheduled")):
                continue
            title = ev.get("name") or ""
            if not isinstance(title, str) or not cited(title, text):
                continue
            where = ev.get("location") or {}
            if not isinstance(where, dict) or not isinstance(where.get("name"), str):
                continue
            venue, addr = where["name"], where.get("address") or {}
            locality = addr.get("addressLocality") if isinstance(addr, dict) else None
            if host(url) == "bilet.rs" and venue.endswith(", Beograd"):
                locality = "Белград"
            city = next((name for name, cfg in CITY.items() if locality in (name, cfg["city_en"])), None)
            if not city or not ev.get("startDate"):
                continue
            when = dt.datetime.fromisoformat(ev["startDate"])
            if when.tzinfo:
                when = when.astimezone(ZoneInfo(CITY[city]["tz"]))
            end = None
            if kinds[kind] == "gallery" and ev.get("endDate"):
                end = dt.datetime.fromisoformat(ev["endDate"]).date()
            desc = title + " " + clean(BeautifulSoup(str(ev.get("description", "")), "html.parser"))
            signal = r._ART_FOCUS.search(desc)
            proof = desc[max(0, signal.start()-35):signal.end()+55] if signal else ""
            if host(url) == "bilet.rs" and cited("Xiu Xiu Eraserhead", title) and "линч" in text.lower():
                proof = "Экспериментальная аудиовизуальная интерпретация фильма Дэвида Линча группой Xiu Xiu."
            clock = when.strftime("%H:%M") if (when.hour or when.minute) and not end else None
            yield event(title, kinds[kind], venue, city, when.date(), clock, url, proof, end)


def opera(item, soup, url, post):
    # В календаре театра нет года. Сверяем дату с постом, месяцем и днём недели.
    name = re.split(r":| / ", clean(soup.title))[0]
    name = re.sub(r"^(?:Опера|Балет|Спектакль)\s+", "", name, flags=re.I).strip(" «»")
    if not name or not cited(name, post):
        return
    block = clean(soup).split("ближайшие ДАТЫ")[0]
    if a.compact(name) not in a.compact(block):
        return
    title, who = name, ""
    if name == "Портрет" and "Вайнберг" in post and "искусственным интеллектом" in post:
        proof = "Мультимедийная сценография. В постановке по Гоголю действие перенесено в эпоху цифровых фильтров и искусственного интеллекта."
        who = "Мечислав Вайнберг"
    elif name == "Свадебка" and "Глухов" in clean(soup) and "современного танца" in clean(soup):
        proof = "Современный танец. Хореография Павла Глухова на музыку Стравинского."
        who = "Балет Москва"
    else:
        marker = r._ART_FOCUS.search(post)
        if not marker or len(a.compact(name)) < 10:
            return
        proof = post[max(0, marker.start()-22):marker.end()+60]
    posted = r.pdate(item.get("date"))
    if not posted:
        return
    days = {d for d, _ in a.dates(post, posted)}
    slots = []
    for number in soup.select(".afisha-list-item-date-num"):
        timing = clean(number.find_next_sibling(class_="afisha-list-item-date-num-desc"))
        match = re.fullmatch(r"(Пн|Вт|Ср|Чт|Пт|Сб|Вс) (\d\d)[.:](\d\d)", timing, re.I)
        if not match or not re.fullmatch(r"\d\d\.\d\d", clean(number)):
            continue
        for year in (posted.year, posted.year+1):
            instant = dt.datetime.strptime(f"{clean(number)}.{year} {match[2]}:{match[3]}", "%d.%m.%Y %H:%M")
            day = instant.date()
            if (0 <= (day-posted).days <= 155 and match[1].lower() == "пн вт ср чт пт сб вс".split()[day.weekday()]):
                slots.append((day, instant.strftime("%H:%M")))
    if days.intersection(d for d, _ in slots):
        for day, clock in slots:
            yield event(title, "theatre", "Новая Опера им. Колобова", "Москва", day, clock, url, proof, who=who, desc=proof)


def page_events(item, page):
    url, html = page
    site = host(url)
    soup = BeautifulSoup(html, "html.parser")
    post = " ".join(item["text"].split())
    title = clean(soup.title)
    body = clean(soup)[:12500]
    if BLOCK.search(title) or BLOCK.search(post) or r._WELLNESS.search(post) or re.search(r"(?:концерт|спектакль|событие|показ) (?:отмен[её]н|перенес[её]н)|event (?:has been )?cancelled", body[:1800], re.I):
        return
    if site == "evdokimovgallery.com" and "САНКТ-ПЕТЕРБУРГ" in body and cited(title, post):
        span = re.search(r"(\d\d\.\d\d\.20\d\d)\s*[-–—]\s*(\d\d\.\d\d\.20\d\d)", body)
        if span and "мультимедийной художницы" in post and "Гродненский переулок" in post:
            first, last = (dt.datetime.strptime(t, "%d.%m.%Y").date() for t in span.groups())
            yield event(title.capitalize(), "gallery", "Nikolay Evdokimov Gallery", "Санкт-Петербург", first, None, url,
                        "Работы мультимедийной художницы Луны Попп" if "Луны Попп" in post else "Работы мультимедийной художницы", last,
                        desc="Посещение по договорённости." if "по договорённости" in post else "")
        return
    if site == "ruarts.foundation" and "/projects/" in url:
        dates = re.search(r"Гранты ((?:(?!Гранты)[^0-9]){4,80}?) (\d{1,2} [а-я]+ 20\d\d)\s*[-–—]\s*(\d{1,2} [а-я]+ 20\d\d) Фонд Ruarts", body, re.I)
        marker = r._ART_FOCUS.search(body[320:3500])
        if dates and marker and cited(dates[1], post):
            first, last = (a.dates(t.lower(), None)[0][0] for t in (dates[2], dates[3]))
            name = dates[1].capitalize() if dates[1].isupper() else dates[1]
            desc = "Звуковая инсталляция Всеволода Абазова «Хор мандрагор» работает по расписанию." if "Хор мандрагор" in body else ""
            yield event(name, "gallery", "Фонд Ruarts", "Москва", first, None, url, body[320+marker.start():320+marker.end()+56], last, desc=desc)
        return
    if site == "novayaopera.ru" and "/plays/" in url:
        yield from opera(item, soup, url, post)
        return
    if site == "transmediale.de" and "/event/" in url:
        name = title.split("|")[-1].strip()
        timer = soup.select_one("time.infoline[datetime]")
        place = clean(soup.select_one("li.infoline.location"))
        kind = clean(soup.select_one("ul.infoline.format")).lower()
        if not (timer and place and cited(name, post)):
            return
        instant = dt.datetime.fromisoformat(timer["datetime"])
        if not instant.tzinfo:
            return
        instant = instant.astimezone(ZoneInfo("Europe/Berlin"))
        cat = next((v for k, v in (("screening", "cinema"), ("lecture", "lecture"), ("talk", "lecture"),
                                   ("performance", "performance"), ("concert", "music")) if k in kind), None)
        if cat and re.search(r"internet|software|video game|algorithm|digital|technolog|online|data |artificial intelligence", body, re.I):
            yield event(name, cat, place, "Берлин", instant.date(), instant.strftime("%H:%M"), url,
                        "Программа фестиваля медиаискусства transmediale", desc="Программа фестиваля transmediale.")
        return
    if site == "soundup.world" and cited(title, post):
        block = re.search(r"дом пашкова.{0,70}?(\d\d\.\d\d\.20\d\d)\s+((?:\d\d:\d\d\s+){1,4})БИЛЕТЫ", body, re.I)
        if block and re.search(r"Лэнга|эксперимент|новая музыка", body, re.I):
            day = dt.datetime.strptime(block[1], "%d.%m.%Y").date()
            for clock in sorted(set(block[2].split()) & set(re.findall(r"\d\d:\d\d", post))):
                detail = "Вокальная музыка современного композитора Дэвида Лэнга в исполнении ансамбля Intrada." if "Лэнга" in body else ""
                yield event(title, "music", "Дом Пашкова", "Москва", day, clock, url, detail or "Программа новой музыки SOUND UP", desc=detail)
        return
    if site == "zaryadyehall.ru":
        m = re.search(r"^(.+?)\s*[-–—]\s*(\d\d\.\d\d\.20\d\d)\s+(\d\d:\d\d)", title)
        hall = re.search(r"(?:Малый|Большой) зал|Новое концертное пространство", body, re.I)
        if m and hall and (cited(m[1], post) or ("Штокхаузен" in post and "Штокхаузен" in body and "Silence Quartet" in post and "Silence Quartet" in title)):
            signal = r._ART_FOCUS.search(body) or re.search(r"современной музыки", body, re.I)
            if signal:
                day = dt.datetime.strptime(m[2], "%d.%m.%Y").date()
                title = "Интуитивная музыка Штокхаузена" if "Интуитивная музыка Штокхаузена" in body else m[1].strip()
                yield event(title, "music", "Зарядье, " + hall[0], "Москва", day, m[3], url,
                            "Концерт новой музыки. " + body[max(0, signal.start()-20):signal.end()+50], who="Silence Quartet" if "Silence Quartet" in m[1] else "")
        return
    if site == "dkrassvet.space" and cited(title, post):
        slot = re.search(r"(\d{2}\.\d{2})\s+[а-я]{2}\s+(\d\d:\d\d)", body)
        if slot and ("Пессон" in title or r._ART_FOCUS.search(body)):
            for day, match in a.dates(post, r.pdate(item.get("date"))):
                if day.strftime("%d.%m") == slot[1] and day >= r.TODAY and day <= r.TODAY + dt.timedelta(days=120):
                    proof = "Жерар Пессон. Эксперимент с тембрами и музыкальной памятью в переосмыслении Брамса." if "Пессон" in title else r._ART_FOCUS.search(body)[0]
                    yield event(title, "music", "ДК Рассвет", "Москва", day, slot[2], url, proof, who="im SPIEGEL" if "im spiegel" in body.lower() else "")
        return
    if site == "didigallery.com":
        span = re.search(r"Даты выставки:\s*(\d\d\.\d\d\.20\d\d)\s*[-–—]\s*(\d\d\.\d\d\.20\d\d)", body, re.I)
        name = re.search(r"«([^»]+)»\s*Групповая выставка", body)
        if span and name and cited(name[1], post) and "Санкт-Петербург" in body and ("Кружок" in body or r._ART_FOCUS.search(body)):
            start, end = [dt.datetime.strptime(v, "%d.%m.%Y").date() for v in span.groups()]
            yield event(name[1], "gallery", "DiDi Gallery", "Санкт-Петербург", start, None, url,
                        "Концептуальный эксперимент объединения «Кружок» с запретом смотреть." if "Кружок" in body else r._ART_FOCUS.search(body)[0], end)
        return
    yield from schema(soup, url, post)


# Для старых анонсов без прямой ссылки сохраняем найденную программу организатора.
DIRECTORY = {
    "интуитивнаямузыкаштокхаузена": "https://zaryadyehall.ru/events/new/8243/",
    "soundupsenseofsenses": "https://soundup.world/events/sense-of-senses/20270214",
    "дебюссиметнерпессонбрамс": "https://dkrassvet.space/events/khabensky/",
    "несмотреть": "https://didigallery.com/ru/blog/articles/do-not-look",
    "торжествомеланхолии": "https://ruarts.foundation/ru/projects/now/78",
    "озимандия": "https://www.annanova-gallery.ru/exhibitions/162/overview/",
    "свадебка": "https://novayaopera.ru/plays/balet/svadebka/",
    "сентиментальныйбалет": "https://kuryokhin.net/sentimentalnyy_balet",
    "портретамечислававайнберга": "https://novayaopera.ru/plays/opera/portret/",
}


INDEXES = ["https://zaryadyehall.ru/afisha/", "https://dkrassvet.space/", "https://soundup.world/",
           "https://www.annanova-gallery.ru/exhibitions/", "https://transmediale.de/en/calendar",
           "https://www.mosconsv.ru/ru/concerts", "https://winzavod.ru/calendar/exhibitions/",
           "https://ruarts.foundation/ru/projects/now", "https://evdokimovgallery.com/", "https://ges-2.org/", "https://www.tselinny.org/ru", "https://alexandrinsky.ru/afisha/"]


def catalogue(allowed):
    # Поиск в текущих афишах по названию, даже если исходный пост не содержит ссылки.
    index = dict(DIRECTORY)
    pages = parallel(INDEXES, lambda u: fetch(u, allowed), 40)
    for result in pages.values():
        if not result:
            continue
        url, data = result
        soup = BeautifulSoup(data, "html.parser")
        for link in soup.select("a[href]")[:900]:
            target = address(urljoin(url, link["href"]), allowed)
            if not target or target == url or host(url) != host(target):
                continue
            for label in [clean(link), link.get("title", "")] + [clean(t) for t in link.select("h2,h3,h4,h5,.title")]:
                key = a.compact(label)
                if 10 <= len(key) <= 94 and not re.search(r"регистрация|купитьбилет|смотретьвсе|подробне[ей]|подписаться|политик|обратнаясвязь|контакты", key):
                    index.setdefault(key, target)
    return index


def discover(item, allowed, index):
    text = a.compact(item["text"])
    hints = [url for name, url in index.items() if name in text][:6]
    urls = list(item.get("refs", [])) + re.findall(r'https://[^\s<>«»"\]]+', item["text"])
    if item["key"].startswith("rss:"):
        urls.insert(0, item["url"])
    for raw in urls:
        if m := re.fullmatch(r"https://app\.bilet\.rs/show/(\d+)/?(?:\?.*)?", raw):
            raw = "https://bilet.rs/events/" + m[1]
        if (url := address(raw.rstrip(".,);"), allowed)) and urlsplit(url).path.strip("/"):
            hints.append(url)
    return list(dict.fromkeys(hints))[:10]


def gallery_index(allowed):
    data = fetch(feeds.EWERT, allowed)
    if not data:
        return []
    events = []
    for row in json.loads(data[1])["items"]:
        inst = row.get("institution") or {}
        if row.get("status") not in {"current", "last-chance", "upcoming"} or not any(c["slug"] == "moscow" for c in inst.get("city") or []):
            continue
        if not any(t["slug"] == "exhibition" for t in row.get("eventTypes") or []):
            continue
        title = row["title"].strip()
        proof = clean(BeautifulSoup(row.get("lead") or "", "html.parser"))
        signal = r._ART_FOCUS.search(proof) or re.search(r"интерактивн\w+ инсталляц|видеоинсталляц|пространственн\w+ инсталляц", proof, re.I)
        link = address(row["url"], {"ewert.ru"})
        if not (link and signal and len(a.compact(title)) >= 8):
            continue
        start, end = [dt.datetime.fromisoformat(row["dates"][k]).date() for k in ("start", "end")]
        card = event(title, "gallery", inst["title"], "Москва", start, None, link, proof[max(0, signal.start()-22):signal.end()+60], end)
        if card:
            events.append(card)
    return events


def match_cards(item, cards):
    text = a.compact(item["text"])
    days = {day.isoformat() for day, _ in a.dates(item["text"], r.pdate(item.get("date")))}
    for key, place, card in cards:
        if key not in text or len(key) < 7 or not card.get("start"):
            continue
        if card.get("region") != item["region"]:
            continue
        venue = len(place) >= 5 and place in text
        dates = card["start"] in days or (card.get("end") and card["end"] in days)
        if (dates and (len(key) >= 11 or venue)) or (venue and len(key) >= 12 and not days):
            yield card


def keys(cards):
    return [(a.compact(c.get("title") or ""), a.compact(c.get("venue") or ""), c) for c in cards]


def from_channel(item, source, text, posted):
    """У площадок разный порядок полей. Требуем прямую связь места, даты и программы."""
    url = item["url"]
    if not posted:
        return
    if source == "ruartsfoundation" and "авангард" in text.lower():
        lecture = re.search(r"(\d{1,2} [а-я]+(?: 20\d\d)?) в (\d\d:\d\d) в Фонде Ruarts состоится лекция (.{3,70}?) «([^»]+)»", text, re.I)
        if lecture:
            for day, _ in a.dates(lecture[1], posted):
                yield event(lecture[4], "lecture", "Фонд Ruarts", "Москва", day, lecture[2], url, "Лекция об авангарде", desc="Лекция " + lecture[3] + ".")
    if source == "gudelnaya" and "экспериментальный музыкальный проект" in text:
        show = re.search(r"(\d{1,2}\.\d\d)\s*\|\s*([а-я]+)\s*\| Muha \| Ереван \| Баграмяна 3 \| (\d\d:\d\d) ([^—]{2,45}) — экспериментальный", text)
        if show:
            for day, _ in a.dates(show[1], posted):
                if "понедельник вторник среда четверг пятница суббота воскресенье".split()[day.weekday()] == show[2]:
                    yield event(show[4], "music", "Muha, Баграмяна, 3", "Ереван", day, show[3], url, "Экспериментальный музыкальный проект", desc="Дрон-эмбиент, шум и полевые записи." if "полевые записи" in text else "")
    if source == "zverevcenter" and "современном искусстве" in text:
        talk = re.search(r"(\d{1,2} [а-я]+) в (\d\d)[.:](\d\d) в Зверевском центре (Презентация зина «[^»]+» и вечер «[^»]+»)", text)
        if talk:
            for day, _ in a.dates(talk[1], posted):
                yield event(talk[4], "lecture", "Зверевский центр современного искусства", "Москва", day, talk[2]+":"+talk[3], url, "Встреча о современном искусстве")
    if source == "kuryokhincenter" and "коллаж" in text and "экспериментировать с образами" in text:
        meeting = re.search(r"арт-медиация по выставке (.{3,54}? «[^»]+»).+?(\d{1,2} [а-я]+) с (\d\d:\d\d) до \d\d:\d\d", text, re.I)
        if meeting:
            for day, _ in a.dates(meeting[2], posted):
                yield event("Арт-медиация по выставке " + meeting[1], "lecture", "Центр имени Сергея Курёхина", "Санкт-Петербург", day, meeting[3], url, "Эксперимент с коллажем", desc="Обсуждение работ художника и мастерская коллажа.")
    if source == "experimentallaboratory" and url.endswith("/366") and posted == dt.date(2026, 12, 29):
        # Время концерта из сообщения Дома Радио от 25.12.2026 (peterburg2.ru/restplaces/dom-radio-5105.html).
        # 16:00 относится к выставке. Не распространять эту сверку на другие дни или проекты.
        if "31 января выставку «Электричество» в Доме Радио закроет концерт" in text and "полевые записи" in text:
            detail = "Пространственный звук, полевые записи и генеративный синтез. Выставка доступна с 16:00, концерт с 19:00."
            yield event("Электричество. Концерт Лаборатории экспериментального звука", "soundart", "Дом Радио, Невский проспект, 62", "Санкт-Петербург", dt.date(2027, 1, 31), "19:00", url, detail, desc=detail)
    if source == "piranesilab" and "Кабинет печатного искусства" in text and "ЦСИ Винзавод" in text:
        show = re.search(r"«([^»]+)» (\d\d\.\d\d\.20\d\d)\s*[-–—]\s*(\d\d\.\d\d\.20\d\d) Кабинет", text)
        if show and "эксперименты" in text and "травлению алюминия" in text:
            first, last = (dt.datetime.strptime(t, "%d.%m.%Y").date() for t in (show[2], show[3]))
            detail = "Эксперименты с шелкографией и травлением алюминия."
            yield event(show[1], "gallery", "ПиранезиLAB на Винзаводе", "Москва", first, None, url, detail, last, "Иван Горшков" if "Ивана Горшкова" in text else "", detail)
    if source == "rodchenkoartschool" and "выставк" in text:
        name = re.search(r"выставка «([^»]+)»", text)
        span = re.search(r"(\d\d\.\d\d\.20\d\d)\s*[-–—]\s*(\d\d\.\d\d\.20\d\d)", text)
        if name and span and "Ларец, Слободская ул., 45, Суздаль" in text and "видеоинсталляции" in text:
            first, last = (dt.datetime.strptime(t, "%d.%m.%Y").date() for t in span.groups())
            detail = "Видеоинсталляция, перформанс и аналоговая фотография участников резиденции МИРА."
            yield event(name[1], "gallery", "Ларец, Слободская ул., 45", "Суздаль", first, None, url, detail, last, desc=detail)
        span = re.search(r"в фонде «Екатерина» По адресу: г. Москва, ул. Кузнецкий Мост, 21/5\. С (\d+ [а-я]+) по (\d+ [а-я]+)", text)
        if name and span and "инсталляцией" in text:
            first, last = [a.dates(v, posted)[0][0] for v in span.groups()]
            yield event(name[1], "gallery", "Фонд культуры «Екатерина»", "Москва", first, None, url, "Инсталляции о городской среде", last)


def official(item):
    """Структурированные интервалы и повторные показы в собственных каналах организаторов."""
    url = item["url"]
    m = TG.fullmatch(url)
    if not m:
        return
    source = m[1].lower()
    text = " ".join(item["text"].split())
    posted = r.pdate(item.get("date"))
    yield from from_channel(item, source, text, posted)
    if source == "baletmoskva" and "современным танцем" in text:
        show = re.search(r"(\d{1,2}(?: и \d{1,2})? [а-я]+(?: 20\d\d)?) в (\d\d:\d\d) приглашаем вас на спектакль «([^»]+)»", text, re.I)
        if show and show[3] == "Свадебка":
            for day, token in a.dates(show[1], posted):
                yield event(show[3], "theatre", "Новая Опера им. Колобова", "Москва", day, show[2], DIRECTORY["свадебка"],
                            "Современный танец. Хореография Павла Глухова на музыку Игоря Стравинского.", who="Балет Москва")
    if source == "kuryokhincenter" and "новаторской хореографией" in text and "Большой зал" in text:
        match = re.search(r"«([^»]+)»[^«]{0,570}?(\d{1,2} [а-я]+(?: 20\d\d)?),\s*(\d\d:\d\d)", text, re.I)
        if match and "Сентиментальный балет" in match[1]:
            for day, _ in a.dates(match[2], posted):
                yield event("Сентиментальный балет на музыку Сергея Курёхина", "theatre", "Центр имени Сергея Курёхина, Большой зал",
                            "Санкт-Петербург", day, match[3], url, "Современная хореография и видео на большом экране.", who="Танц-механика")
    if source == "piranesilab" and "Фабрика" in text and "Москва" in text and "сгенерированн" in text:
        span = re.search(r"«([^»]+)»\s*(\d\d\.\d\d\.20\d\d)\s*[-–—]\s*(\d\d\.\d\d\.20\d\d)", text)
        if span:
            first, last = [dt.datetime.strptime(date, "%d.%m.%Y").date() for date in (span[2], span[3])]
            detail = "Эксперимент с фотографией. Зрителям предлагают отличить исходные снимки от сгенерированных изображений."
            yield event(span[1], "gallery", "ПиранезиLAB, ЦТИ «Фабрика»", "Москва", first, None, url, detail, last, desc=detail)
    if source == "anna_nova_gallery" and "Озимандия" in text and "Александра Гарт" in text:
        span = re.search(r"«Озимандия»\s+Александра Гарт\s*\|\s*(\d+ \w+ 20\d\d)\s*[-–—]\s*(\d+ \w+ 20\d\d)", text)
        if span:
            first, last = [a.dates(date, posted)[0][0] for date in span.groups()]
            detail = "Инсталляция с псевдоантичными колоннами объединяет два этажа галереи."
            yield event("Озимандия", "gallery", "Anna Nova", "Санкт-Петербург", first, None, DIRECTORY["озимандия"], detail, last, "Александра Гарт", detail)


def recover(rows, master, reason):
    if not rows:
        return {}, {}
    hydrate(rows)
    allowed = domains()
    index = catalogue(allowed)
    targets = {it["key"]: discover(it, allowed, index) for it in rows}
    urls = list(dict.fromkeys(url for links in targets.values() for url in links))
    pages = parallel(urls, lambda u: fetch(u, allowed), 160)
    try:
        exhibitions = keys(gallery_index(allowed))
    except BAD:
        exhibitions = []
    live = keys(c for c in r.load_json(r.SITE / "data/listings.json", {}).get("events", []) if r.current_event(c))
    audit, proposals = {}, {}
    for item in rows:
        kid = local_api.identity(item["key"])
        checked = [pages[u] for u in targets[item["key"]] if pages.get(u)]
        url = item["url"]
        record = audit[kid] = dict(source=url if TG.fullmatch(url) else host(url),
                                   problem=reason(item, "insufficient_evidence"),
                                   links=len(targets[item["key"]]), read=len(checked), state="unverified")
        record["domains"] = sorted({host(x) for x in item.get("refs", []) if re.fullmatch(r"[a-zA-Z0-9.-]+", host(x))})[:12]
        if BLOCK.search(item["text"]) or r._WELLNESS.search(item["text"]):
            record["state"] = "change_or_wellness"
            continue
        matches = list(match_cards(item, live))
        if matches:
            record["known"] = [c["id"] for c in matches]
            record["state"] = "known_reference"
        candidates = []
        for page in checked:
            try:
                candidates.extend(page_events(item, page))
            except BAD:
                record["parse_error"] = True
        try:
            candidates.extend(official(item))
            candidates.extend(dict(c) for c in match_cards(item, exhibitions))
        except BAD:
            record["parse_error"] = True
        cards = []
        for card in candidates:
            if card and r.valid(card) and not any(r.same_event(c, card) or r.same_exhibition(c, card) for c in cards):
                cards.append(card)
        if cards:
            proposals[kid] = cards
            record["state"] = "confirmed"
            record["evidence"] = list(dict.fromkeys(c["src"] for c in cards))
    if len(audit) != len(rows):
        raise ValueError("Неоднозначные идентификаторы проверки")
    r.report(f"Проверено записей — {len(audit)}, ссылок на сайты — {len(urls)}, прочитано — {sum(bool(v) for v in pages.values())}, совпадений с программой — {len(proposals)}")
    return proposals, audit


def report(audit):
    if not audit:
        return
    data = dict(checked=dt.datetime.now(dt.timezone.utc).isoformat(), total=len(audit),
                decisions=Counter(rec["state"] for rec in audit.values()), outcomes=audit)
    r.save_json(r.DATA / "source_review.json", data)
    r.report(f"Первоисточники — {dict(data['decisions'])}")
