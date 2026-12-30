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
    for offset in range(3):
        month = (today.month - 1 + offset) % 12 + 1
        try:
            soup = BeautifulSoup(get(BDT + f"?month={month}").content, "html.parser")
        except requests.RequestException:
            continue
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


def read_feeds(headers, report):
    cache = {}

    def get(url):
        if url not in cache:
            response = requests.get(url, headers=headers, timeout=(6, 14))
            response.raise_for_status()
            cache[url] = response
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
        for rows in pool.map(read, (exhibitions, conservatory, sound_museum, bdt, myth)):
            yield from rows
    yield from read(digest)  # Используем уже прочитанные страницы консерватории.
