"""Проверяемые расписания. Работают и при недоступности модели."""
import datetime as dt
from concurrent.futures import ThreadPoolExecutor
import json
import re
from urllib.parse import urljoin
from zoneinfo import ZoneInfo

import requests
from bs4 import BeautifulSoup


MOSCOW = dict(city="Москва", city_en="Moscow", country="Россия", country_en="Russia",
              region="ru", tz="Europe/Moscow", importance=3, tba=False, press=False, tg=False)
EWERT = "https://ewert.ru/wp-json/art-current/v1/map-items"
STUDIO = "https://www.mosconsv.ru/ru/groups/22015"
CHANNEL = "https://t.me/s/studionewmusic"
ENSEMBLE = "Ансамбль солистов «Студия новой музыки»"


def exhibition(item):
    place = item.get("institution") or {}
    if (item.get("status") not in {"current", "last-chance", "upcoming"}
            or not any(c["slug"] == "moscow" for c in place.get("city") or [])
            or not any(t["slug"] == "exhibition" for t in item.get("eventTypes") or [])
            or not item["url"].startswith("https://ewert.ru/exhibition/")):
        return
    dates = item["dates"]
    start = dt.datetime.fromisoformat(dates["start"]).date()
    end = dt.datetime.fromisoformat(dates["end"]).date()
    title = item["title"].strip()
    media = {m["slug"]: m["name"] for m in item["mediums"]}
    # Простого присутствия инсталляции среди экспонатов недостаточно.
    focus = media.keys() & {"digital", "videoart", "multimedia", "sound", "performance"}
    if (not focus or not title or not place.get("title") or
            re.search(r"новогодн\w* [её]лк|базар|арт.преми|традиционные ценности|мастера центральной академии", title, re.I)):
        return
    methods = ", ".join(media[m] for m in sorted(media))
    who = ", ".join(a["title"] for a in (item.get("artists") or [])[:5])
    cat = "media" if ("videoart" in media or "digital" in media) and "installation" in media else "gallery"
    if "sound" in media and len(media) <= 3:
        cat = "soundart"
    return dict(MOSCOW, title=title, cat=cat, who=who, venue=place["title"], address=place.get("address") or "",
                start=start.isoformat(), end=end.isoformat(), time=None, src=item["url"], srcName="Эверт",
                desc=(who + ". " if who else "") + methods + ".", _art_evidence=methods)


def exhibitions(get):
    records = get(EWERT).json()["items"]
    for item in records:
        try:
            event = exhibition(item)
            if event:
                yield event
        except (ValueError, KeyError, TypeError, AttributeError):
            continue


def concert_page(soup, url):
    for script in soup.select('script[type="application/ld+json"]'):
        try:
            data = json.loads(script.get_text())
        except ValueError:
            continue
        for row in (data if isinstance(data, list) else data.get("@graph", [data])):
            if row.get("@type") != "MusicEvent" or row.get("eventStatus") != "https://schema.org/EventScheduled":
                continue
            place = row["location"]
            if place["address"].get("addressLocality") != "Москва" or row.get("url") != url:
                continue
            when = dt.datetime.fromisoformat(row["startDate"])
            if not when.tzinfo:
                continue
            when = when.astimezone(ZoneInfo(MOSCOW["tz"]))
            return dict(MOSCOW, cat="music", title=row["name"], who=ENSEMBLE, venue=place["name"],
                        address=place["address"].get("streetAddress") or "", src=url, srcName="Московская консерватория",
                        start=when.date().isoformat(), time=when.strftime("%H:%M"), end=None,
                        desc=row.get("description") or ENSEMBLE, _art_evidence=ENSEMBLE)


def conservatory(get):
    soup = BeautifulSoup(get(STUDIO).content, "html.parser")
    if "студия новой музыки" not in soup.get_text(" ", strip=True).lower():
        raise ValueError("Изменилась страница ансамбля")
    links = dict.fromkeys(a["href"] for a in soup.select('a[href^="/ru/concert/"]'))
    for path in list(links)[:24]:
        url = urljoin(STUDIO, path)
        try:
            event = concert_page(BeautifulSoup(get(url).content, "html.parser"), url)
            if event:
                yield event
        except (requests.RequestException, ValueError, KeyError, TypeError, AttributeError) as exc:
            print("Программа консерватории", path, type(exc).__name__)


MONTHS = "января февраля марта апреля мая июня июля августа сентября октября ноября декабря".split()


def studio_program(post, get):
    """В дайджесте ансамбля у каждого концерта свой блок и билетная ссылка.
    Публикуем только при совпадении дня с полной датой на странице зала.
    """
    text = post.select_one(".tgme_widget_message_text")
    if not text or "дайджест" not in text.get_text().lower():
        return
    for block in text.select("blockquote"):
        lines = [str(x).strip() for x in block.previous_siblings if not getattr(x, "name", None) and str(x).strip()]
        label = next((line for line in lines if line.isupper() and len(line) > 5), None)
        ticket = block.select_one("a[href]")
        program = block.get_text(" ", strip=True)
        day = re.search(r"(\d{1,2})\s+([а-я]+)\s*\|\s*([^✦]+)", program, re.I)
        if not (label and ticket and day and day[2].lower() in MONTHS and "В программе" in program):
            continue
        url = ticket["href"]
        if not url.startswith(("https://meloman.ru/concert/", "https://centrezotov.ru/events/", "https://www.mosconsv.ru/ru/concert/")):
            continue
        try:
            soup = BeautifulSoup(get(url).content, "html.parser")
            if url.startswith("https://www.mosconsv.ru/"):
                event = concert_page(soup, url)
                if event and event["start"][5:] == f"{MONTHS.index(day[2].lower())+1:02}-{int(day[1]):02}":
                    yield event
                continue
            if url.startswith("https://meloman.ru/"):
                stamp = soup.select_one("time[datetime]")["datetime"]
                when = dt.datetime.strptime(stamp, "%d.%m.%Y %H:%M")
            else:
                stamp = re.search(r"\b\d{2}\.\d{2}\.\d{2}\s+\d{2}:\d{2}\b", soup.get_text(" ", strip=True))
                when = dt.datetime.strptime(stamp[0], "%d.%m.%y %H:%M")
            if when.day != int(day[1]) or when.month != MONTHS.index(day[2].lower()) + 1:
                continue
            yield dict(MOSCOW, title=label.capitalize(), cat="music", who=ENSEMBLE, venue=day[3].strip(),
                       start=when.date().isoformat(), time=when.strftime("%H:%M"), end=None, src=url,
                       srcName="Студия новой музыки", desc=ENSEMBLE + ". " + program.split("В программе", 1)[1].split("✦")[0].strip(" —." ) + ".",
                       _art_evidence=program.split("✦")[0][:300])
        except (requests.RequestException, ValueError, KeyError, TypeError, AttributeError) as exc:
            print("Дайджест ансамбля", url, type(exc).__name__)


def digest(get):
    soup = BeautifulSoup(get(CHANNEL).content, "html.parser")
    for post in soup.select(".tgme_widget_message[data-post]"):
        yield from studio_program(post, get)


PETERSBURG = dict(MOSCOW, city="Санкт-Петербург", city_en="Saint Petersburg")
SOUND = "https://soundmuseumspb.ru/events"
BDT = "https://www.bdt.spb.ru/afisha/"
MYTH = "https://t.me/s/mythgallery"


def sound_museum(get):
    soup = BeautifulSoup(get(SOUND).content, "html.parser")
    for card in soup.select('[itemprop="blogPost"]'):
        link = card.select_one("h2 a[href]")
        info = card.select_one(".item-intro")
        if not link or not info:
            continue
        year = re.match(r"^/events/(20\d\d)/", link["href"])
        title = link.get_text(" ", strip=True)
        text = info.get_text(" ", strip=True)
        when = re.match(r"(\d{1,2})\s+([а-я]+),?\s*([а-я]+)?,?\s*(\d{1,2}:\d{2})", text.lower())
        if not year or not when or when[2] not in MONTHS:
            continue
        if not re.search(r"improv sessions|electroacoustic|электроакуст|экспериментальн|свободн\w* импровизац|саунд[- ]арт|гранулярн\w* синтез", text, re.I):
            continue
        try:
            date = dt.date(int(year[1]), MONTHS.index(when[2])+1, int(when[1]))
            stamp = dt.datetime.strptime(when[4], "%H:%M").strftime("%H:%M")
        except ValueError:
            continue
        weekdays = "понедельник вторник среда четверг пятница суббота воскресенье".split()
        if when[3] in weekdays and weekdays[date.weekday()] != when[3]:
            continue
        program = info.select_one("p:nth-of-type(2)")
        who = program.get_text(" ", strip=True).removeprefix(title).strip() if program else ""
        yield dict(PETERSBURG, title=title, cat="soundart", who=who[:220], venue="Музей звука",
                   start=date.isoformat(), time=stamp, end=None, src=urljoin(SOUND, link["href"]),
                   srcName="Музей звука", desc="Программа экспериментальной музыки в Музее звука.",
                   _art_evidence=text[:230])


def bdt(get):
    today = dt.datetime.now(ZoneInfo("Europe/Moscow")).date()
    for offset in range(4):
        month = (today.month - 1 + offset) % 12 + 1
        try:
            soup = BeautifulSoup(get(BDT + f"?month={month}").content.decode("utf-8", "replace"), "html.parser")
        except requests.RequestException as exc:
            print("БДТ", month, type(exc).__name__, getattr(getattr(exc, "response", None), "status_code", ""))
            continue
        print("БДТ", month, "программ", len(soup.select(".cell-name a.h5")), "с датами", len(soup.select('.cell-ticket a[href*="/t_"]')))
        for title in soup.select('.cell-name a.h5[href^="/spektakli/"]'):
            row = title.find_parent(class_="cell-name")
            program = row.get_text(" ", strip=True)
            method = re.search(r"экспериментальн\w* проект|постдраматическ\w*|спектакль[- ]инсталляция|саунд[- ]арт|сайт[- ]специфик", program, re.I)
            if not method:
                continue
            place = row.parent.select_one(".cell-place")
            ticket = row.parent.select_one('.cell-ticket a[href*="/t_"]')
            stamp = ticket and re.search(r"/t_(\d{8})_(\d{4})_", ticket["href"])
            if not place or not stamp or re.search(r"отмена|перенес[её]н", program, re.I):
                continue
            try:
                when = dt.datetime.strptime(stamp[1] + stamp[2], "%Y%m%d%H%M")
            except ValueError:
                continue
            clock = when.strftime("%H:%M")
            if when.month != month or clock not in program or when.date() < today:
                continue
            venue = list(place.stripped_strings)
            if not venue:
                continue
            yield dict(PETERSBURG, title=title.get_text(" ", strip=True), cat="theatre", venue=venue[0],
                       address=", ".join(venue[1:]), srcName="БДТ имени Г. А. Товстоногова", src=urljoin(BDT, title["href"]),
                       start=when.date().isoformat(), end=None, time=clock, _art_evidence=method[0],
                       desc=method[0].capitalize() + " Большого драматического театра имени Г. А. Товстоногова.")


def myth(get):
    soup = BeautifulSoup(get(MYTH).content, "html.parser")
    for post in soup.select('.tgme_widget_message[data-post^="mythgallery/"]'):
        body = post.select_one(".tgme_widget_message_text")
        if not body:
            continue
        intro = body.get_text(" ", strip=True).split(".", 1)[0]
        if not re.search(r"в галерее MYTH", intro, re.I) or "выставки" not in intro:
            continue
        heading = None
        for block in body.select("blockquote"):
            label = block.select_one("b")
            if label:
                heading = label.get_text(" ", strip=True).strip("«» ")
            text = block.get_text(" ", strip=True)
            stamp = re.search(r"(\d{1,2})\s+([а-я]+)\s+(20\d\d),?\s+(\d{2}:\d{2})$", text)
            if not heading or heading not in intro or not stamp or stamp[2] not in MONTHS:
                continue
            if not re.search(r"интермедиальн|ретрофутуризм|медиаарт|концептуальн|экспериментальн", heading + " " + text, re.I) and not re.search(
                    r"интермедиальная встреча\s+«\s*" + re.escape(heading), intro, re.I):
                continue
            try:
                date = dt.date(int(stamp[3]), MONTHS.index(stamp[2])+1, int(stamp[1]))
                clock = dt.datetime.strptime(stamp[4], "%H:%M").strftime("%H:%M")
            except ValueError:
                continue
            yield dict(PETERSBURG, title=heading, cat="lecture", venue="Галерея MYTH", srcName="Telegram @mythgallery",
                       tg=True, src="https://t.me/" + post["data-post"], start=date.isoformat(), end=None, time=clock,
                       desc="Встреча в рамках параллельной программы выставки в галерее MYTH.", _art_evidence=intro[:340])
            heading = None


AFISHA = "https://www.afisha.ru"
SECTIONS = ("exhibition/modern_art", "exhibition/new_media", "exhibition/installations", "exhibition/video",
            "theatre/experimental", "theatre/contemp_dance", "theatre/performance")


def schedule_event(row, city):
    if row.get("IsItemFromAnotherCity") or city not in ("msk", "spb"):
        return
    location = (row.get("Notice") or {}).get("Place") or {}
    path = (row.get("Url") or "").split("#")[0].split("?")[0]
    if (not (location.get("Url") or "").startswith(f"/{city}/") or not location.get("Name")
            or not path.startswith(("/performance/", "/exhibition/"))):
        return
    info = row["ScheduleInfo"]
    if info.get("TimeZoneOffset") != "+03:00":
        return
    start = dt.datetime.fromisoformat(info["MinScheduleDate"])
    title = row["Name"].strip()
    genres = {g["ShortName"]: g["Name"] for g in row["Genres"]["Links"]}
    if genres.keys() & {"trade_exhibition", "natural-science_exhibitions", "for_kids", "kids", "master-classes",
                         "musicals", "comedies", "circus", "musical_plays", "childrens_plays", "lectures"}:
        return
    if re.search(r"иллюзионн|детск|для детей|шоу|йог[аиеу]|кабаре|медитаци|новогодн|самоцвет|магические камни|мюзикл|квест|мастер-класс|экскурси", title, re.I):
        return
    end = clock = None
    if row["Type"] == "Exhibition":
        end = dt.datetime.fromisoformat(info["MaxScheduleDate"]).date().isoformat()
        if "new_media" in genres or ("video" in genres and "installations" in genres):
            cat = "media"
        elif "modern_art" in genres and genres.keys() & {"installations", "performance", "video", "mixed_technique"}:
            cat = "gallery"
        else:
            return
    elif row["Type"] == "Performance":
        # MaxScheduleDate у спектаклей обозначает последний показ, а не непрерывный период.
        if not (genres.keys() & {"experimental", "contemp_dance"} or set(genres) == {"performance"}):
            return
        cat = "performance" if set(genres) == {"performance"} else "theatre"
        if start.hour or start.minute:
            clock = start.strftime("%H:%M")
    else:
        return
    genres_text = ", ".join(genres.values())
    return dict(MOSCOW if city == "msk" else PETERSBURG, title=title, cat=cat, venue=location["Name"],
                address=location.get("Address") or "", start=start.date().isoformat(), end=end, time=clock,
                src=AFISHA + path, srcName="Афиша", desc=genres_text + ".", _art_evidence=genres_text)


def afisha(get):
    seen = set()
    failures = 0
    for section in SECTIONS:
        for city in ("msk", "spb"):
            try:
                html = get(f"{AFISHA}/{city}/schedule_{section}/").content.decode("utf-8")
                # Читаем только сериализованные данные расписания. Скрипты сайта не выполняются.
                data, _ = json.JSONDecoder().raw_decode(html.split("['root'] = ", 1)[1].lstrip())
                items = data["model"]["ScheduleWidget"]["Items"]
            except (requests.RequestException, ValueError, IndexError, KeyError, TypeError) as exc:
                failures += 1
                print("Расписание Афиши", city, section, type(exc).__name__)
                if failures >= 3:
                    break
                continue
            for item in items:
                try:
                    ev = schedule_event(item["Tile"], city)
                    if not ev:
                        continue
                    key = (city, ev["src"], ev["start"], ev["time"])
                    if key not in seen:
                        seen.add(key)
                        yield ev
                except (ValueError, KeyError, TypeError, AttributeError):
                    continue
        if failures >= 3:
            raise ValueError("Не удалось прочитать три страницы расписания")


IRCAM = "https://www.ircam.fr/en/events"


def ircam(get):
    soup = BeautifulSoup(get(IRCAM).content, "html.parser")
    for link in soup.select('a[href^="/en/events/"]'):
        title = link.select_one("h3")
        lines = [p.get_text(" ", strip=True) for p in link.select("p")]
        if not title or len(lines) < 2 or not link.get_text(" ", strip=True).startswith("Concert "):
            continue
        try:
            date = dt.datetime.strptime(lines[-2], "%b %d, %Y, %I:%M %p")
        except ValueError:
            continue
        if not re.search(r"Paris|Ircam|Pompidou|Maison de la Radio", lines[-1], re.I):
            continue
        name = title.get_text(" ", strip=True)
        yield dict(title=name, title_en=name, city="Париж", city_en="Paris", country="Франция", country_en="France",
                   cat="music", importance=4, region="world", tz="Europe/Paris", tba=False, press=False, tg=False,
                   desc="Концерт в программе парижского института новой музыки IRCAM.", desc_en="IRCAM concert program.",
                   start=date.date().isoformat(), time=date.strftime("%H:%M"), end=None, venue=lines[-1],
                   src=urljoin(IRCAM, link["href"]), srcName="IRCAM", _art_evidence="IRCAM — concert")


DOC = "https://www.teatrdoc.ru/schedule/"
ALEX = "https://alexandrinsky.ru/afisha-i-bilety/kalendar/"


def teatrdoc(get):
    soup = BeautifulSoup(get(DOC).content, "html.parser")
    dates = {}
    for tag in soup.select(".day[data-date]:not(.noactive)"):
        try:
            date = dt.datetime.strptime(tag["data-date"], "%Y-%m-%d").date()
        except ValueError:
            continue
        label = f"{'пн вт ср чт пт сб вс'.split()[date.weekday()]}, {date.day} {MONTHS[date.month-1]}"
        dates[label] = date
    for label in soup.select(".item > .date"):
        date = dates.get(label.get_text(" ", strip=True).lower())
        if not date:
            continue
        for card in label.parent.select(".events .event"):
            link = card.select_one('.title a[href^="/schedule/"]')
            place = card.select_one('.loc a[href^="/areas/"]')
            stamp = card.select_one(".time")
            if not (link and place and stamp) or place["href"] not in {"/areas/doc-industrial/", "/areas/doc-na-lesnoj/"}:
                continue
            name = link.get_text(" ", strip=True)
            clock = stamp.get_text(strip=True)
            if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", clock):
                continue
            info = card.select_one(".short_desc")
            about = info.get_text(" ", strip=True) if info else ""
            if re.search(r"детск|для детей|[её]лка|тренинг|мастер-класс|экскурсия|занятие", name + " " + about[:110], re.I):
                continue
            venue = place.get_text(" ", strip=True)
            address = place.parent.get_text(" ", strip=True).removeprefix(venue).strip(" ()")
            yield dict(MOSCOW, title=name, cat="theatre", start=date.isoformat(), end=None, time=clock,
                       srcName="Театр.doc", src=urljoin(DOC, link["href"]), venue=venue, address=address,
                       desc="Показ из репертуара независимого документального театра Театр.doc.",
                       _art_evidence="Документальный театр — Театр.doc")


def new_stage(get):
    today = dt.datetime.now(ZoneInfo("Europe/Moscow")).date()
    by_url = {}
    for offset in range(2):
        month = (today.month - 1 + offset) % 12 + 1
        year = today.year + (today.month - 1 + offset) // 12
        soup = BeautifulSoup(get(ALEX + f"?month={month}&year={year}").content, "html.parser")
        for cell in soup.select("td"):
            day = cell.select_one('a[href*="ajax.php?date="]')
            if not day:
                continue
            try:
                date = dt.datetime.strptime(day["href"].split("?date=")[-1], "%d.%m.%Y").date()
            except ValueError:
                continue
            if date < today or date.month != month or date.year != year:
                continue
            for marker in cell.select(".box-calendar-event .marker-new-scene"):
                link = marker.parent.select_one('.box-calendar-event_txt a[href^="/afisha-i-bilety/"]')
                if not link:
                    continue
                title = link.get_text(" ", strip=True)
                if re.search(r"группа |новый год|экскурсия|детск|презентация альбома", title, re.I):
                    continue
                by_url.setdefault(urljoin(ALEX, link["href"]), {})[date] = title
    for url, shows in list(by_url.items())[:25]:
        try:
            page = BeautifulSoup(get(url).content, "html.parser")
        except requests.RequestException:
            continue
        text = page.get_text(" ", strip=True)
        method = re.search(r"документальн\w* (?:театр|читк)\w*|медиаарт\w*|перформанс\w*|экспериментальн\w* (?:театр|спектакль|проект)|"
                           r"междисциплинарн\w* импровизац\w*|современн\w* (?:танец|танца|хореограф\w*)", text, re.I)
        if not method:
            continue
        for heading in page.select("h2.tickets-calendar__title"):
            stamp = heading.get_text(" ", strip=True).lower()
            for date, title in shows.items():
                match = re.fullmatch(rf"0?{date.day}\s+{MONTHS[date.month-1]}\s+([012]\d:[0-5]\d)", stamp)
                if not match or int(match[1][:2]) >= 24:
                    continue
                cat = "performance" if re.search("медиаплэйс|перформанс", title, re.I) else "theatre"
                yield dict(PETERSBURG, title=title, cat=cat, venue="Новая сцена Александринского театра",
                           start=date.isoformat(), end=None, time=match[1], src=url, srcName="Александринский театр",
                           desc="Программа Новой сцены имени Вс. Мейерхольда.", _art_evidence=method[0])


CEAM = "https://ceam.space/events/"
PHIL = "https://meloman.ru"
GRM = "https://www.104.fr/fr/programmation/"


def ceam(get):
    seen = set()
    soup = BeautifulSoup(get(CEAM).content, "html.parser")
    for link in soup.select(".thumbnail-wrap a.thumb[data-title][href]"):
        text = " ".join(link.find_parent(class_="thumbnail-wrap").stripped_strings)
        stamp = re.search(r"(\d{1,2})\s*\.\s*(\d{2})\s*\.\s*(20\d\d)\D{1,18}(\d\d:\d\d)", text)
        url = urljoin(CEAM, link["href"])
        if not stamp or not url.startswith("https://ceam.space/") or url in seen:
            continue
        try:
            when = dt.datetime.strptime(f"{stamp[3]}-{stamp[2]}-{stamp[1]} {stamp[4]}", "%Y-%m-%d %H:%M")
        except ValueError:
            continue
        if when.date() < dt.datetime.now(ZoneInfo("Europe/Moscow")).date():
            continue
        venue = next((name for pattern, name in [("артемьев|артемьeв", "Арт-пространство «Артемьев»"),
                      ("дк рассвет", "ДК Рассвет"), ("рахманиновский зал", "Рахманиновский зал консерватории"),
                      ("камерный зал филармонии", "Камерный зал Московской филармонии")]
                      if re.search(pattern, text, re.I)), None)
        if not venue:
            continue
        seen.add(url)
        yield dict(MOSCOW, title=link["data-title"].strip(), who="ЦЭАМ", cat="music", venue=venue,
                   src=url, srcName="ЦЭАМ", start=when.date().isoformat(), time=stamp[4], end=None,
                   desc="Программа Центра электроакустической музыки Московской консерватории.",
                   festival="Биомеханика" if "биомехани" in text.lower() else None,
                   _art_evidence="Центр электроакустической музыки")


BIOMECHANICS = "https://ceam.space/biomechanic/"


def festival_program(text):
    """В расписании ЦЭАМ год указан один раз в заголовке программы."""
    months = "января февраля марта апреля мая июня июля августа сентября октября ноября декабря".split()
    text = " ".join(text.split())
    span = re.search(r"\bС (\d{1,2}) (\w+) по (\d{1,2}) (\w+) (20\d\d) года в Москве", text, re.I)
    if not span or not re.search(r"фестиваль электроакустической", text, re.I):
        return
    try:
        start = dt.date(int(span[5]), months.index(span[2].lower()) + 1, int(span[1]))
        end = dt.date(int(span[5]), months.index(span[4].lower()) + 1, int(span[3]))
    except ValueError:
        return
    schedule = re.search(r"\bПрограмма\s+(?=→|\d{1,2} )(.+?)(?:Партн[её]ры|Информационные партн[её]ры|$)", text)
    if not schedule:
        return
    data = schedule[1]
    lines = list(re.finditer(r"\b(\d{1,2}) (" + "|".join(months) + r")(?:\s*·\s*((?:[01]?\d|2[0-3]):[0-5]\d))?\s+", data))
    for i, stamp in enumerate(lines):
        try:
            day = dt.date(start.year, months.index(stamp[2]) + 1, int(stamp[1]))
        except ValueError:
            continue
        if not start <= day <= end:
            continue
        line = data[stamp.end():lines[i+1].start() if i+1 < len(lines) else len(data)].strip(" →")
        location = re.search(r" (Рахманиновский зал Московской консерватории|Арт-пространство «Артемьев»|ДК Рассвет|Московский театр «Новая опера».*|Московская филармония)$", line, re.I)
        if not location or re.search(r"отмен|перенос", line, re.I):
            continue
        title, venue = line[:location.start()].strip(), location[1]
        if not title or len(title) > 160:
            continue
        if venue == "Московская филармония" and "Камерном зале Филармонии" in text:
            venue = "Камерный зал Московской филармонии"
        yield dict(MOSCOW, title=title, cat="music", festival="Биомеханика", venue=venue,
                   src=BIOMECHANICS, srcName="ЦЭАМ", start=day.isoformat(), time=stamp[3], end=None,
                   desc="Концерт фестиваля электроакустической и мультимедийной музыки «Биомеханика».",
                   _art_evidence="Фестиваль электроакустической и мультимедийной музыки")


def biomechanics(get):
    page = BeautifulSoup(get(BIOMECHANICS).content, "html.parser")
    yield from festival_program(page.get_text(" ", strip=True))


def philharmonic(get):
    today = dt.datetime.now(ZoneInfo("Europe/Moscow")).date()
    for offset in range(5):
        month = (today.month - 1 + offset) % 12 + 1
        year = today.year + (today.month - 1 + offset) // 12
        code = "jan feb mar apr may jun jul aug sep oct nov dec".split()[month - 1]
        try:
            page = get(f"{PHIL}/concert/~{code}_sovremennaya-muzyka_{year}/")
        except requests.RequestException:
            continue
        soup = BeautifulSoup(page.content, "html.parser")
        for card in soup.select("article.article-ticket"):
            clock = card.select_one("time[datetime]")
            cover = card.select_one('.article-ticket__picture a[href^="/concert/"] img[alt]')
            hall = card.select_one(".article-ticket__toolbar .editor p")
            if not (clock and cover and hall):
                continue
            try:
                when = dt.datetime.strptime(clock["datetime"], "%d.%m.%Y %H:%M")
            except ValueError:
                continue
            if (when.month, when.year) != (month, year) or when.date() < today:
                continue
            venue = " ".join(hall.stripped_strings)
            if not re.search(r"зал|филармония", venue, re.I) or re.search(r"отмен[её]н|перенос", card.get_text(" ", strip=True), re.I):
                continue
            title = " ".join(cover["alt"].split())
            if not title or re.search(r"детск|для детей|джаз|рок-групп|мюзикл", title, re.I):
                continue
            url = urljoin(PHIL, cover.find_parent("a")["href"])
            yield dict(MOSCOW, title=title, cat="music", venue=venue, start=when.date().isoformat(),
                       time=when.strftime("%H:%M"), end=None, src=url, srcName="Московская филармония",
                       desc="Концерт из программы современной музыки Московской филармонии.",
                       _art_evidence="Современная музыка — раздел новой музыки Московской филармонии")


def grm(get):
    # Даты сеансов берём из time[datetime] с часовым поясом, не из названия сезона.
    today = dt.datetime.now(ZoneInfo("Europe/Paris")).date()
    season = today.year - int(today.month < 8)
    prefix = f"{GRM}saison-{season}-{season+1}/concert/"
    urls = [prefix + f"live-electronics-{season+1}", prefix + "focus-8"]
    for url in urls:
        try:
            soup = BeautifulSoup(get(url).content, "html.parser")
        except requests.RequestException:
            continue
        if not re.search(r"Ina\s+GRM", soup.get_text(" ", strip=True), re.I):
            continue
        for tag in soup.select('script[type="application/ld+json"]'):
            try:
                rows = json.loads(tag.get_text()).get("@graph", [])
            except (ValueError, AttributeError):
                continue
            for row in rows:
                if row.get("@type") != "Event" or row.get("location", {}).get("address", {}).get("addressLocality") != "Paris":
                    continue
                if row.get("eventStatus") and not row["eventStatus"].endswith("EventScheduled"):
                    continue
                first = dt.datetime.fromisoformat(row["startDate"])
                last = dt.datetime.fromisoformat(row["endDate"])
                times = {first}
                for tagtime in soup.select('div[class*="_dates_"] time[datetime]'):
                    when = dt.datetime.fromisoformat(tagtime["datetime"]).astimezone(ZoneInfo("Europe/Paris"))
                    if first <= when < last:
                        times.add(when)
                for when in sorted(times):
                    if when.date() < today:
                        continue
                    yield dict(city="Париж", city_en="Paris", country="Франция", country_en="France", region="world",
                               tz="Europe/Paris", title=row["name"], title_en=row["name"], who="INA GRM", cat="music",
                               venue=row["location"]["name"], start=when.date().isoformat(), time=when.strftime("%H:%M"), end=None,
                               src=url, srcName="CENTQUATRE Paris", importance=4, tba=False, tg=False, press=False,
                               desc="Программа электроакустической музыки INA GRM в Париже.", _art_evidence="Электроакустическая музыка INA GRM")


EFLUX = "https://www.e-flux.com"
# Сопоставление сразу двух полей защищает от одноимённых городов в разных странах.
_PLACES = {
    ("Seoul", "South Korea"): ("Сеул", "Южная Корея", "Asia/Seoul"),
    ("Aspen", "United States"): ("Аспен", "США", "America/Denver"),
    ("New York", "United States"): ("Нью-Йорк", "США", "America/New_York"),
    ("Los Angeles", "United States"): ("Лос-Анджелес", "США", "America/Los_Angeles"),
    ("Milan", "Italy"): ("Милан", "Италия", "Europe/Rome"),
    ("Rome", "Italy"): ("Рим", "Италия", "Europe/Rome"),
    ("Venice", "Italy"): ("Венеция", "Италия", "Europe/Rome"),
    ("Berlin", "Germany"): ("Берлин", "Германия", "Europe/Berlin"),
    ("Munich", "Germany"): ("Мюнхен", "Германия", "Europe/Berlin"),
    ("London", "United Kingdom"): ("Лондон", "Великобритания", "Europe/London"),
    ("Paris", "France"): ("Париж", "Франция", "Europe/Paris"),
    ("Amsterdam", "Netherlands"): ("Амстердам", "Нидерланды", "Europe/Amsterdam"),
    ("Brussels", "Belgium"): ("Брюссель", "Бельгия", "Europe/Brussels"),
    ("Vienna", "Austria"): ("Вена", "Австрия", "Europe/Vienna"),
    ("Tokyo", "Japan"): ("Токио", "Япония", "Asia/Tokyo"),
    ("Hong Kong", "China"): ("Гонконг", "Китай", "Asia/Hong_Kong"),
    ("Barcelona", "Spain"): ("Барселона", "Испания", "Europe/Madrid"),
    ("Madrid", "Spain"): ("Мадрид", "Испания", "Europe/Madrid"),
}


def announcement(row, url):
    if row.get("@type") != "Event" or row.get("url", url).rstrip("/") != url.rstrip("/"):
        return
    if row.get("eventStatus") and not row["eventStatus"].endswith("EventScheduled"):
        return
    start, end = (dt.date.fromisoformat(row[k]) for k in ("startDate", "endDate"))
    location = row["location"]
    address = location["address"]
    city = address["addressLocality"].strip()
    country = (address.get("addressCountry") or address.get("addressRegion") or "").strip()
    if country in ("USA", "US", "United States of America"):
        country = "United States"
    if (city, country) not in _PLACES or start > end or not location.get("name"):
        return
    ru_city, ru_country, zone = _PLACES[city, country]
    title = row["name"].strip()
    desc = BeautifulSoup(row.get("description") or "", "html.parser").get_text(" ", strip=True)
    if not re.search(r"exhibition|installation|bienni?ale|biennial|retrospective", desc, re.I) or re.search(
            r"open call|deadline|applications?|fellowship|residency|symposium|call for", desc, re.I):
        return
    evidence = re.search(r"sound art|sound installation|media art|video art|site.specific|conceptual|experimental|interdisciplinary|digital art|light installation|contemporary art\b(?! museum| center| centre)", desc, re.I)
    if not evidence:
        return
    cat = "gallery"
    if re.search(r"sound art|sound installation", desc, re.I):
        cat = "soundart"
    elif re.search(r"video art|media art|digital art|light installation", desc, re.I):
        cat = "media"
    elif re.search(r"biennale|biennial", title, re.I):
        cat = "biennial"
    return dict(title=title, title_en=title, city=ru_city, city_en=city, country=ru_country,
                country_en=country, venue=location["name"], region="world", tz=zone, cat=cat,
                start=start.isoformat(), end=end.isoformat(), time=None, importance=3, src=url,
                srcName="e-flux", desc="", desc_en=desc[:420], _art_evidence=evidence.group())


def eflux(get):
    archive = BeautifulSoup(get(EFLUX + "/archive").content, "html.parser")
    links = dict.fromkeys(a["href"] for a in archive.select("a[href]")
                          if re.fullmatch(r"/announcements/\d+/[\w-]+/?", a["href"]))
    failures = 0
    for path in list(links)[:18]:
        url = EFLUX + path
        try:
            soup = BeautifulSoup(get(url).content, "html.parser")
        except requests.RequestException:
            failures += 1
            if failures >= 2:
                raise
            continue
        for tag in soup.select('script[type="application/ld+json"]'):
            try:
                for row in json.loads(tag.get_text()).get("@graph", []):
                    event = announcement(row, url)
                    if event:
                        yield event
            except (TypeError, KeyError, ValueError, AttributeError):
                continue


WINZAVOD = "https://winzavod.ru/calendar/exhibitions/"


def winzavod_event(item, page, url):
    """Сверка с календарём ЦСИ. Год начала всегда берём из полной даты API."""
    dates = item["dates"]
    start = dt.datetime.fromisoformat(dates["start"]).date()
    end = dt.datetime.fromisoformat(dates["end"]).date()
    if not (0 < (end-start).days < 366):
        return
    title = item["title"].strip()
    heading = page.select_one(".exhibition-type__name")
    span = page.select_one(".exhibition-type__date")
    point = page.select_one(".exhibition-type__point")
    if not (heading and point and span and title and title.casefold() in heading.get_text(" ", strip=True).casefold()):
        return
    raw = " ".join(span.get_text(" ", strip=True).lower().split())
    if not re.fullmatch(rf"0?{start.day} {MONTHS[start.month-1]}(?: {start.year})?\s*[-–—]\s*"
                        rf"0?{end.day} {MONTHS[end.month-1]} {end.year}", raw):
        return
    venue = point.get_text(" ", strip=True)
    body = " ".join(page.get_text(" ", strip=True).split()).split(heading.get_text(" ", strip=True), 1)[-1][:5500]
    if re.search(r"дихроичн\w+ пл[её]нк", body, re.I) and re.search(r"зеркал", body, re.I):
        detail = "Оптический эксперимент с зеркалами и дихроичной плёнкой. Цвет меняется при движении зрителя."
    elif all(part in body.lower() for part in ("резиденци", "интервью", "дневник", "альманах", "фотоснимк")):
        detail = "Междисциплинарное исследование. Художники соединяют фотографии, интервью и дневники в выставке и альманахе."
    elif (signal := re.search(r"видеоарт|звуков\w+ инсталляц|медиаарт|генеративн\w+ график|цифров\w+ искусств", body, re.I)):
        detail = next((s.strip() for s in re.split(r"(?<=[.!?])\s+", body) if signal[0] in s and len(s) <= 310), "")
        if not detail:
            return
    else:
        return
    who = ", ".join(x["title"] for x in (item.get("artists") or [])[:4])
    return dict(MOSCOW, title=title, cat="gallery", who=who, venue=venue + ", ЦСИ Винзавод",
                start=start.isoformat(), end=end.isoformat(), time=None, src=url, srcName="ЦСИ Винзавод",
                desc=detail, _art_evidence=detail)


def winzavod(get):
    page = BeautifulSoup(get(WINZAVOD).content, "html.parser")
    links = {a["href"].strip("/").split("/")[-1]: urljoin(WINZAVOD, a["href"]) for a in page.select('a[href]')
             if re.fullmatch(r"/calendar/exhibitions/[a-z0-9_-]+/", a["href"])}
    failures = 0
    for item in get(EWERT).json()["items"]:
        slug = (item.get("url") or "").rstrip("/").split("/")[-1]
        if slug not in links or item.get("status") not in {"current", "last-chance", "upcoming"}:
            continue
        try:
            if exhibition(item):  # already covered by the main map feed
                continue
            res = get(links[slug])
            record = winzavod_event(item, BeautifulSoup(res.content, "html.parser"), links[slug])
            if record:
                yield record
        except requests.RequestException:
            failures += 1
            if failures >= 2:
                raise
        except (ValueError, KeyError, TypeError, AttributeError):
            continue


def read_feeds(headers, report):
    cache = {}

    def get(url):
        if url not in cache:
            response = requests.get(url, headers=headers, timeout=(6, 14))
            response.raise_for_status()
            if not url.startswith(AFISHA):
                cache[url] = response
            else:
                return response
        return cache[url]

    def read(source):
        events = []
        try:
            events.extend(source(get))
        except (requests.RequestException, ValueError, KeyError, TypeError, AttributeError) as exc:
            report(f"⚠ {source.__name__} — сбой источника ({type(exc).__name__})")
        report(f"{source.__name__} — получено {len(events)}")
        return events

    # Площадки не ждут друг друга. Для сохранения стабильных id объединяем в порядке списка.
    with ThreadPoolExecutor(max_workers=5) as pool:
        for rows in pool.map(read, (afisha, new_stage, bdt, teatrdoc, exhibitions, conservatory, sound_museum, myth, ircam, ceam, philharmonic, grm, eflux, biomechanics, winzavod)):
            yield from rows
    yield from read(digest)  # Используем уже прочитанные страницы консерватории.
