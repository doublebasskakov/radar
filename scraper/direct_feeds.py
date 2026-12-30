"""Проверяемые расписания. Работают и при недоступности модели."""
import datetime as dt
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


def read_feeds(headers, report):
    cache = {}

    def get(url):
        if url not in cache:
            response = requests.get(url, headers=headers, timeout=(6, 14))
            response.raise_for_status()
            cache[url] = response
        return cache[url]

    for source in (exhibitions, conservatory, digest):
        count = 0
        try:
            for event in source(get):
                yield event
                count += 1
        except (requests.RequestException, ValueError, KeyError, TypeError, AttributeError) as exc:
            report(f"⚠ {source.__name__} — сбой источника ({type(exc).__name__})")
        report(f"{source.__name__} — получено {count}")
