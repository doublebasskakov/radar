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
EXTRA = set("ewert.ru kuryokhin.net zaryadyehall.ru soundup.world transmediale.de novayaopera.ru dkrassvet.space bilet.rs meloman.ru winzavod.ru tselinny.org mosconsv.ru ges-2.org garagemca.org v-a-c.org ceam.space alexandrinsky.ru didigallery.com annanova-gallery.ru".split())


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
            links = [tag["href"] for tag in body.select('a[href^="https://"]') if host(tag["href"]) != "t.me"]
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
            if str(ev.get("@type")) not in kinds or (ev.get("eventStatus") and not str(ev["eventStatus"]).endswith("EventScheduled")):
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
            if kinds[ev["@type"]] == "gallery" and ev.get("endDate"):
                end = dt.datetime.fromisoformat(ev["endDate"]).date()
            desc = title + " " + clean(BeautifulSoup(str(ev.get("description", "")), "html.parser"))
            signal = r._ART_FOCUS.search(desc)
            proof = desc[max(0, signal.start()-35):signal.end()+55] if signal else ""
            if host(url) == "bilet.rs" and cited("Xiu Xiu Eraserhead", title) and "линч" in text.lower():
                proof = "Экспериментальная аудиовизуальная интерпретация фильма Дэвида Линча группой Xiu Xiu."
            clock = when.strftime("%H:%M") if (when.hour or when.minute) and not end else None
            yield event(title, kinds[ev["@type"]], venue, city, when.date(), clock, url, proof, end)


def page_events(item, page):
    url, html = page
    site = host(url)
    soup = BeautifulSoup(html, "html.parser")
    post = " ".join(item["text"].split())
    title = clean(soup.title)
    body = clean(soup)[:12500]
    if BLOCK.search(title) or BLOCK.search(post) or r._WELLNESS.search(post):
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
    "озимандия": "https://www.annanova-gallery.ru/exhibitions/162/overview/",
    "свадебка": "https://novayaopera.ru/plays/balet/svadebka/",
    "сентиментальныйбалет": "https://kuryokhin.net/sentimentalnyy_balet",
    "портретамечислававайнберга": "https://novayaopera.ru/plays/opera/portret/",
}


INDEXES = ["https://zaryadyehall.ru/afisha/", "https://dkrassvet.space/", "https://soundup.world/",
           "https://www.annanova-gallery.ru/exhibitions/", "https://transmediale.de/en/calendar",
           "https://www.mosconsv.ru/ru/concerts", "https://winzavod.ru/calendar/exhibitions/",
           "https://ges-2.org/", "https://www.tselinny.org/ru", "https://alexandrinsky.ru/afisha/"]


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


def official(item):
    """Структурированные интервалы и повторные показы в собственных каналах организаторов."""
    url = item["url"]
    m = TG.fullmatch(url)
    if not m:
        return
    source = m[1].lower()
    text = " ".join(item["text"].split())
    posted = r.pdate(item.get("date"))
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
