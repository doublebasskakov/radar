"""Разбор очереди после тематического анализа. Не публикуем предположений модели."""
from collections import Counter, defaultdict
import datetime as dt
import json
from pathlib import Path
import re
import time
from urllib.parse import urlsplit

if __package__:
    from . import local_api
else:
    import local_api

MONTHS = ("янв фев мар апр мая июн июл авг сен окт ноя дек".split(),
          "jan feb mar apr may jun jul aug sep oct nov dec".split())
M = (r"(?:янв(?:ар[ьяе])?|фев(?:рал[ьяе])?|мар(?:т[ае]?)?|апр(?:ел[ьяе])?|ма[йяе]|июн[ьяе]?|июл[ьяе]?|"
     r"авг(?:уст[ае]?)?|сен(?:т(?:ябр[ьяе])?)?|окт(?:ябр[ьяе])?|ноя(?:бр[ьяе])?|дек(?:абр[ьяе])?|"
     r"jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|"
     r"sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\b\.?")
DATE_PREFIX = re.compile(r"(?<![\d:./])(?:\d{1,2}\s*(?:,|и\b|and\b|[-–—])\s*){1,8}$", re.I)
DATES = re.compile(
    r"(?<!\d)(?:(20\d\d)-(\d\d)-(\d\d)\b|"
    r"(\d{1,2})\s+Word(?:\s*,?\s*(20\d\d)\b)?|"
    r"Eng\s+(\d{1,2})(?:st|nd|rd|th)?\b(?:,?\s+(20\d\d)\b)?|"
    r"(\d{1,2})[./](\d{1,2})(?:[./](\d{2,4}))?(?![\d.])|"
    r"\b(сегодня|завтра|tonight|today|tomorrow)\b)".replace("Word", "(" + M + ")").replace("Eng", r"\b(" + M + ")"), re.I)
CLOCK = re.compile(r"(?<!\d)([01]?\d|2[0-3]):([0-5]\d)(?!\d)")
NO_SHOW = re.compile(r"отмен[её]н|переносит|перенес[её]н|переносим|перенесли(?!\s+(?:гоголевский\s+)?(?:сюжет|действие|геро))|не состоится|cancelled|canceled|postponed", re.I)
CALL = re.compile(r"open[ -]?call|при[её]м заявок|объявляем набор|дедлайн|дата подачи заявок|ваканси[яи]|apply now|call for applications", re.I)
PROGRAM = re.compile(r"выставк|открыти[ея]|вернисаж|концерт|фестивал|показ|лекци|перформанс|инсталляц|спектакл|дискусси|экспозиц|биеннале|exhibition|concert|performance|opening|screening|festival|installation|bienni?al|public talk", re.I)
DETAIL = re.compile(r"билет|вход|регистраци|приглашаем|приходите|состоится|откроет|пройд[её]т|премьера|будет работать|ticket|register|admission|join us|on view|opens on", re.I)
TEMPORAL = re.compile(r"до конца|до середины|сегодня|завтра|послезавтра|выходн|следующ\w+ недел|понедельник|вторник|сред[ау]\b|четверг|пятниц|суббот|воскресень|январ|феврал|март[ае]|апрел|\bма[йяе]\b|ию[нл][яе]|август|сентябр|октябр|ноябр|декабр|tomorrow|today|weekend|until|through|tonight", re.I)


def month_number(s):
    prefix = s[:3].lower()
    if prefix in {"май", "мае"}:
        return 5
    return next(row.index(prefix)+1 for row in MONTHS if prefix in row)


def dates(text, posted):
    """Дата публикации служит точкой отсчёта для относительных дат и рубежа года."""
    result = []
    # Сохраняем координаты совпадений, но не принимаем часть URL за дату события.
    text = re.sub(r"https?://\S+", lambda m: " " * len(m[0]), text, flags=re.I)
    prev_end = 0
    for match in DATES.finditer(text):
        previous, prev_end = prev_end, match.end()
        y, m, d, rd, rm, ry, em, ed, ey, nd, nm, ny, relative = match.groups()
        try:
            if relative:
                if posted:
                    tomorrow = relative.lower() in ("завтра", "tomorrow")
                    result.append((posted + dt.timedelta(days=int(tomorrow)), match))
                continue
            if em and em[:3].lower() not in MONTHS[1]:
                continue
            month = int(m or nm) if m or nm else month_number(rm or em)
            day = int(d or rd or ed or nd)
            year = y or ry or ey or ny
            if not year:
                if not posted:
                    continue
                year = posted.year + int(posted.month >= 11 and month <= 3)
            elif len(year) == 2:
                year = 2000 + int(year)
            date = dt.date(int(year), month, day)
            if rd and (prefix := DATE_PREFIX.search(text, previous, match.start())):
                for token in re.compile(r"\d{1,2}").finditer(text, prefix.start(), prefix.end()):
                    try:
                        result.append((date.replace(day=int(token[0])), token))
                    except ValueError:
                        continue
            result.append((date, match))
        except (ValueError, StopIteration):
            continue
    return result


def venue(r, text, key):
    places = {(place, city) for regex, place, city in r._POST_VENUES if re.search(regex, text, re.I)}
    for regex, place, city in (
        (r"арт[- ]пространств\w* «?Артемьев", "Арт-пространство «Артемьев»", "Москва"),
        (r"ДК (?:«|\")?Рассвет", "ДК Рассвет", "Москва"),
        (r"\bтеатр\w* «?Новая опера", "Новая Опера им. Колобова", "Москва"),
        (r"Рахманиновск\w+ зал\w* (?:Московской )?консерватории", "Рахманиновский зал консерватории", "Москва"),
        (r"\bтеатр\s*\.\s*doc\b", "Театр.doc", "Москва"),
        (r"музе[йея] (?:современного искусства )?«?Эрарта", "Эрарта", "Санкт-Петербург"),
        (r"центр\w* (?:имени )?Сергея Кур[её]хина", "Центр имени Сергея Курёхина", "Санкт-Петербург"),
    ):
        if re.search(regex, text, re.I):
            places.add((place, city))
    if key.lower().startswith("tg:v2:newstageprojects/") and re.search(r"нов\w+ сцен", text, re.I):
        places.add(("Новая сцена Александринского театра", "Санкт-Петербург"))
    if len(places) != 1:
        return None
    place, city = places.pop()
    for clue, name in ((r"\bв Москв[еу]", "Москва"), (r"\bв (Санкт-)?Петербург", "Санкт-Петербург"),
                       (r"\bв Казани", "Казань"), (r"\bв Екатеринбург", "Екатеринбург")):
        if city != name and re.search(clue, text, re.I):
            return None
    return place, city


def extract_one(r, item, text, facts, signal, prediction):
    if item["region"] != "ru" or not signal or not PROGRAM.search(text):
        return
    days = {day for day, match in facts}
    if len(days) != 1 or len(facts) > 2 or not item["url"].startswith("https://"):
        return
    day, quote = facts[0]
    if not r.matches_day(quote[0], day) and quote[0].lower() not in {"сегодня", "завтра"}:
        return
    if re.search(r"гастрол|дедлайн|вспоминаем|состоял[аи]?с[ья]|прош[её]л|онлайн|детск|медитац|мастер-класс|экскурси|скидк|расписание|\bдо\s+\d|\d\s*[-–—]\s*\d|\d+,\s*\d+\s+\w+", text, re.I):
        return
    times = {f"{int(h):02d}:{m}" for h, m in CLOCK.findall(text)}
    where = venue(r, text, item["key"])
    if len(times) != 1 or not where or not DETAIL.search(text):
        return
    place, city = where
    titles = {s.strip() for s in re.findall(r"«([^«»]{3,110})»", text) if s.strip().casefold() not in place.casefold()}
    if len(titles) != 1:
        return
    title = titles.pop()
    categories = [cat for regex, cat in r._POST_KINDS if re.search(regex, text, re.I)]
    if not categories:
        return
    cat = prediction["category"] if prediction["category"] in categories else categories[0]
    if cat == "gallery":
        title = f"Вернисаж «{title}»"
    zone = "Asia/Yekaterinburg" if city in {"Пермь", "Екатеринбург"} else "Europe/Moscow"
    return dict(title=title, cat=cat, city=city, country="Россия", country_en="Russia", region="ru", tz=zone,
                venue=place, start=day.isoformat(), time=times.pop(), end=None, src=item["url"],
                srcName=item["srcName"], tg=item["key"].startswith("tg:"), importance=3, desc="",
                _img=item.get("img"), _art_evidence=text[max(0, signal.start()-35):signal.end()+65])


def compact(text):
    return re.sub(r"[\W_]+", "", text.casefold().replace("ё", "е"))


def assess(r, item, prediction, by_day):
    text = re.sub(r"^\(Город площадки:[^\n]*\)\s*", "", item["text"])
    text = " ".join(text.split())
    posted = r.pdate(item.get("date"))
    facts = dates(text, posted)
    possible = {day for day, match in facts if r.TODAY <= day <= r.TODAY + dt.timedelta(days=400)}
    signal = r._ART_FOCUS.search(text) or r._METHOD.search(text)
    if r._WELLNESS.search(text) or re.search(r"\bмедитаци[яиюй]\b", text, re.I):
        return "wellness", None
    if NO_SHOW.search(text):
        return "change" if possible and PROGRAM.search(text) else "cancelled", None
    if CALL.search(text) and not (PROGRAM.search(text) and DETAIL.search(text)):
        return "applications", None
    if not facts and r.linked_program(item):
        return "date_check", None
    if not possible:
        # Не отбрасываем неоднозначную дату, диапазон месяцев и дни недели как архив.
        residual = DATES.sub(" ", text)
        ambiguous = TEMPORAL.search(residual) or re.search(r"\b20\d\d\b", residual)
        if facts and not ambiguous and max(day for day, _ in facts) < r.TODAY:
            return "expired", None
        if not facts and not ambiguous and not (PROGRAM.search(text) and (signal or DETAIL.search(text))):
            return "no_date", None
        if not (signal or (PROGRAM.search(text) and (DETAIL.search(text) or prediction["margin"] > 0))):
            return "no_announcement", None
        return "date_check", None
    if not signal and not PROGRAM.search(text) and not DETAIL.search(text) and prediction["margin"] <= 0:
        return "unrelated", None
    if len(possible) == 1:
        day = next(iter(possible))
        source = compact(text)
        for name, card in by_day[day]:
            if name in source and (card.get("src") == item["url"] or
                    (card.get("venue") and compact(card["venue"]) in source and not _different_session(text, card))):
                return "existing", None
    if not signal and not (PROGRAM.search(text) or (prediction["margin"] > 0 and DETAIL.search(text))):
        return "no_art_evidence", None
    event = extract_one(r, item, text, facts, signal, prediction)
    if event and r.valid(event):
        return "confirmed", event
    return "event_check", None


def _different_session(text, card):
    return bool(card.get("time") and any(f"{int(h):02d}:{m}" != card["time"] for h, m in CLOCK.findall(text)))


REVIEW = {"date_check", "event_check", "change"}


def analyze(r, rows, master, classify=local_api.classify):
    started = time.monotonic()
    fingerprint = local_api.snapshot(rows)
    predictions = classify(rows)
    if len(rows) != len(predictions):
        raise ValueError("Локальный API разобрал пакет не полностью")
    by_day = defaultdict(list)
    for card in master:
        start = r.pdate(card.get("start"))
        title = compact(card.get("title") or "")
        if start and start >= r.TODAY and len(title) >= 9:
            by_day[start].append((title, card))
    result, labels, pending, events = {}, Counter(), [], []
    for item, prediction in zip(rows, predictions):
        status, event = assess(r, item, prediction, by_day)
        key = item["key"]
        label = prediction["category"]
        result[local_api.identity(key)] = [status, label]
        labels[label if prediction["margin"] > 0 else "other"] += 1
        if event:
            events.append(event)
        if status in REVIEW:
            priority = {"event_check": 0, "change": 1, "date_check": 2}[status]
            item["rank"] = (priority, -prediction["margin"])
            pending.append(item)
    counts = Counter(pair[0] for pair in result.values())
    report = dict(checked=dt.datetime.now(dt.timezone.utc).isoformat(), model=local_api.MODEL,
                  revision=local_api.REV, snapshot=fingerprint, received=len(rows), analyzed=len(result),
                  elapsed_seconds=round(time.monotonic()-started, 1), decisions=counts, topics=labels,
                  sources=Counter(it["region"] for it in rows), review=len(pending), outcomes=result)
    return report, pending, events


def apply(r, pool, state, master, required=False):
    # Длинные страницы с несколькими событиями разбираются отдельно в process_queue.
    unique = {}
    for region, groups in pool.items():
        for group in groups:
            for row in group:
                if not row.get("long") and (required or r._DATE_HINT.search(row["text"]) or r.linked_program(row)):
                    row["region"] = region
                    unique.setdefault(row["key"], row)
    if not unique:
        if required:
            raise ValueError("Очередь не восстановлена")
        return {}, 0
    rows = list(unique.values())
    report, pending, events = analyze(r, rows, master)
    keep = {it["key"] for it in pending}
    resolved = set(unique) - keep
    added = r.merge(master, events)
    for group in pool.values():
        for items in group:
            for row in items:
                if row["key"] in unique and "audit" in row:
                    audit = row["audit"]
                    audit["local"] = audit.get("local", 0) + 1
            items[:] = [row for row in items if row["key"] not in resolved]
    state["seen"].extend(sorted(resolved))
    state["retry"] = sorted(set(state.get("retry", []))-resolved)
    report.update(added=added, resolved=len(resolved))
    r.report(f"E5 — проверено {report['analyzed']} из {len(rows)}, добавлено {added}, для уточнения {len(keep)}")
    r.report(f"Решения E5 — {dict(report['decisions'])}")
    return report, added


def backlog():
    """Обрабатываем именно сохранённые версии текстов, без сетевого перечитывания каналов."""
    from . import robot as r
    path = Path(".radar-queue.json")
    rows = json.loads(path.read_text(encoding="utf-8"))
    state = r.load_json(r.STATE_FILE, None)
    master = r.load_json(r.EVENTS_FILE, None)
    if not isinstance(master, list) or not isinstance(state, dict) or not rows:
        raise ValueError("Нужны целые исходные данные")
    digest = local_api.snapshot(rows)
    pool = {region: [[row] for row in rows if row["region"] == region] for region in {row["region"] for row in rows}}
    report, _ = apply(r, pool, state, master, required=True)
    if report["snapshot"] != digest or report["analyzed"] != len(rows):
        raise RuntimeError("Расхождение с исходной очередью")
    remaining = [row for groups in pool.values() for group in groups for row in group]
    for row in remaining:
        row.pop("rank", None)
    if len(remaining) + report["resolved"] != len(rows):
        raise RuntimeError("Нарушена целостность очереди")
    # В Git уходят только обезличенные ключи и результаты, без исходных текстов.
    state["seen"] = list(dict.fromkeys(state["seen"]))[-20000:]
    r.save_json(r.EVENTS_FILE, master)
    r.save_json(r.STATE_FILE, state)
    r.save_json(r.DATA / "backlog.json", report)
    current = r.load_json(r.DATA / "collection.json", {})
    current["pending"] = len(remaining)
    current["local_api"] = {k: v for k, v in report.items() if k != "outcomes"}
    r.save_json(r.DATA / "collection.json", current)
    r.save_json(path, remaining)
    # В журнале только ссылки на открытые посты, у которых подтверждена дата и нужна проверка.
    for row in remaining:
        if report["outcomes"][local_api.identity(row["key"])][0] == "event_check" and re.fullmatch(
                r"https://t\.me/[A-Za-z0-9_]+/\d+", row["url"]):
            print("Нужна сверка", row["url"])


if __name__ == "__main__":
    backlog()
