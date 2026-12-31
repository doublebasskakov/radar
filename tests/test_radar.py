import datetime as dt

import pytest

from scraper import robot


@pytest.fixture(autouse=True)
def fixed_today(monkeypatch):
    # Искусственные HTTP 429 и счётчики тестовых пакетов не относятся к рабочей афише.
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    monkeypatch.setattr(robot, "TODAY", dt.date(2026, 11, 26))


@pytest.mark.parametrize(
    ("start", "end", "tba", "expected"),
    [
        ("2025-11-28", None, False, False),
        ("2025-12", None, True, False),
        ("2026-10", None, True, False),
        ("2026-11", None, True, True),
        ("2026-02-30", None, False, False),
        ("2026-11-29", "2026-11-28", False, False),
        ("2026-11-01", "2027-01-10", False, True),
        ("2027-03-12", None, False, True),
    ],
)
def test_current_event(start, end, tba, expected):
    assert robot.current_event({"start": start, "end": end, "tba": tba}) is expected


@pytest.mark.parametrize(
    ("date_quote", "announcement", "published", "start", "expected"),
    [
        ("28 ноября 2025", "Архив: 28 ноября 2025", None, "2026-11-28", False),
        ("28 ноября 2027", "Афиша: 28 ноября 2027", None, "2027-11-28", True),
        ("28 ноября", "Афиша: 28 ноября", "2025-11-20", "2026-11-28", False),
        ("19 января", "Афиша: 19 января", "2026-12-01", "2027-01-19", True),
        ("28 ноября 2026", "Архив: 28 ноября 2025", None, "2026-11-28", False),
    ],
)
def test_source_confirms_year(date_quote, announcement, published, start, expected):
    event = {"start": start, "date_quote": date_quote}
    assert robot.source_confirms_date(event, {"text": announcement, "date": published}) is expected


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("Музей йоги: аудиовизуальное путешествие", True),
        ("Медитативный вечер в Планетарии 1", True),
        ("Guided Meditation", True),
        ("Практика цигун", True),
        ("Выставка Ильи Жаркова «Ботанические медитации»", False),
        ("Саунд-арт и полевые записи", False),
    ],
)
def test_editorial_scope(title, expected):
    assert robot.outside_scope({"title": title}) is expected


@pytest.mark.parametrize(("venue", "src", "city"), [
    ("Новая сцена", "https://t.me/newstageprojects/3197", "Санкт-Петербург"),
    ("Новая сцена им. Вс. Мейерхольда", "https://t.me/newstageprojects/3196", "Санкт-Петербург"),
    ("Большой театр (Новая сцена)", "https://t.me/bolshoi_theatre/11905", "Москва"),
    ("Театр Et Cetera", "https://t.me/newstageprojects/1", "Москва"),
])
def test_stage_city(venue, src, city):
    event = {"city": "Москва", "venue": venue, "src": src}
    robot.normalize_stage_city(event)
    assert event["city"] == city


# Эталон по редакционным замечаниям и программе t.me/moscownoisemanufactory/1151.
# Дата проверки фиксирована до открытия фестиваля.
EDITORIAL_CASES = [
    ("index-fest-2026-vladimir-martynov-index-iii-psaruman-moscow", "soundart", "11-25", "19:00", "Москва"),
    ("indexfest-index-solo", "soundart", "11-25", "21:00", "Москва"),
    ("indexfest-rushana-stolyarov", "soundart", "11-26", "20:00", "Москва"),
    ("indexfest-nesterov-mirele", "soundart", "11-27", "19:00", "Москва"),
    ("indexfest-zerolines", "soundart", "11-27", "21:00", "Москва"),
    ("indexfest-vasiliev-arkadius-padre", "soundart", "11-28", "21:00", "Москва"),
    ("index-fest-2026-index-iii-resonance-party-moscow", "club", "11-28", "23:00", "Москва"),
    ("indexfest-friends-closing", "soundart", "11-29", "19:00", "Москва"),
    ("snm-magiya-prisutstviya", "music", "11-19", "19:00", "Москва"),
    ("snm-magiya-lecture", "lecture", "11-19", "17:00", "Москва"),
    ("course-psychoacoustics-phenomenology-of-sound-moscow", "soundart", "11-25", "19:00", "Москва"),
    ("ilya-zharkov-botanical-meditations-st-petersbur", "gallery", "11-13", None, "Санкт-Петербург"),
    ("program-of-works-by-alexander-scriabin-moscow", "music", "11-28", "19:30", "Санкт-Петербург"),
]
EXCLUDED_CASES = [
    "index-fest-2026-rushana-anton-stolyarov-index-iii-dmitry-ero-moscow",
    "index-fest-2026-index-iii-solo-concert-moscow",
    "index-fest-2026-oleg-nesterov-mire-le-anastasia-terelya-inde-moscow",
    "index-fest-2026-xandr-vasiliev-arkadius-padre-moscow",
    "index-fest-2026-zerolines-index-iii-dmitry-eroshin-dmitry-re-moscow",
    "resonance-party-at-rndm-club-moscow",
    "index-fest-iii-contemporary-music-festival-moscow",
    "index-fest-opening-concert-moscow",
    "botanical-meditations-saint-peters",
    "created-nature-concert-by-studio-of-new-music-ensemble-moscow",
    "yoga-museum-audiovisual-journey-through-centuries-st-petersbur",
    "meditative-evening-at-planetarium-1-nizhny-novgo",
]


def test_editorial_examples_through_build(tmp_path, monkeypatch):
    master = robot.load_json(robot.EVENTS_FILE, [])
    by_id = {e['id']: e for e in master}
    wanted = {row[0] for row in EDITORIAL_CASES} | set(EXCLUDED_CASES)
    fixtures = [by_id[key] for key in sorted(wanted)]
    monkeypatch.setattr(robot, 'TODAY', dt.date(2026, 11, 19))
    monkeypatch.setattr(robot, 'EVENTS_FILE', tmp_path / 'master.json')
    monkeypatch.setattr(robot, 'SITE', tmp_path / 'site')
    monkeypatch.setenv('AFISHA_IMAGES', '0')
    robot.save_json(robot.EVENTS_FILE, fixtures)
    robot.build()
    public = {e['id']: e for e in robot.load_json(robot.SITE / 'data/events.json', {})['events']}
    assert not set(EXCLUDED_CASES).intersection(public)
    for key, cat, day, clock, city in EDITORIAL_CASES:
        actual = public[key]
        assert (actual['cat'], actual['start'], actual.get('time'), actual['city']) == (cat, '2026-' + day, clock, city), key


def test_bot_date_search():
    from bot import bot
    sample = dict(id='show', title='Выставка', city='Москва', region='ru', src='https://example.org', start='2026-11-24', end='2026-11-27')
    rows = [sample, {**sample, 'city': 'Казань', 'title': 'Другой город'}, {**sample, 'tba': True, 'title': 'Без даты'}]
    result = bot.date_reply(rows, 'Москва', ['26.11.2026'])
    assert 'Выставка' in result and 'Другой город' not in result and 'Без даты' not in result
    assert 'событий нет' in bot.date_reply(rows, 'Москва', ['2026-11-28'])
    assert 'Проверьте дату' in bot.date_reply(rows, 'Москва', ['31.11.2026'])


def test_model_formats_and_truncated_batches():
    row = {"title": "Новая музыка"}
    assert robot.parse_events([row]) == [row]
    assert robot.parse_events('[{"title":"A"}]\n[{"title":"B"}]') == [{"title":"A"}, {"title":"B"}]
    assert robot.parse_events('[]') == []
    for invalid in ("", "not JSON", "[{}]", "[]\n[{", "{\"error\":1}"):
        with pytest.raises(ValueError):
            robot.parse_events(invalid)


def test_cloudflare_can_return_native_list(monkeypatch):
    class Reply:
        status_code, ok = 200, True

        def raise_for_status(self):
            pass

        def json(self):
            return {"result": {"response": [{"title": "Концерт"}]}}
    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", "0" * 32)
    monkeypatch.setenv("CLOUDFLARE_API_TOKEN", "test")
    monkeypatch.setattr(robot.requests, "post", lambda *a, **k: Reply())
    monkeypatch.setattr(robot, "_cf_usage", dict(robot._cf_usage))
    assert robot.parse_events(robot.cloudflare_text("test")) == [{"title": "Концерт"}]


def test_retry_until_page_verified(monkeypatch):
    state = {"seen": [], "pages": {}}
    source = {"url": "https://example.org/program"}
    class Page:
        text = "<p>Концерт. Экспериментальная музыка. 13 января 2027</p>"

        def raise_for_status(self):
            pass
    monkeypatch.setattr(robot.requests, "get", lambda *a, **k: Page())
    batch = robot.fetch_page(source, state)
    assert batch and state["pages"] == {}
    master = []
    item = dict(title="Концерт", city="Москва", cat="music", start="2027-01-13", end="null",
                time="null", src_index="0", art_evidence="Экспериментальная музыка", date_quote="14 января 2027")
    monkeypatch.setattr(robot, "llm_text", lambda _: "broken")
    assert robot.process_queue({"ru": [batch]}, state, master) == 0
    assert robot.fetch_page(source, state) == batch
    monkeypatch.setattr(robot, "llm_text", lambda _: [item])
    assert robot.process_queue({"ru": [batch]}, state, master) == 0
    assert robot.fetch_page(source, state) == batch
    item["date_quote"] = "13 января 2027"
    assert robot.process_queue({"ru": [batch]}, state, master) == 1
    assert not master[0].get("end") and not master[0].get("time")
    assert robot.fetch_page(source, state) == []


def test_separate_performances_same_year():
    master = []
    show = dict(title="Экспериментальный театр", city="Москва", cat="theatre", start="2026-12-01", time="16:00")
    assert robot.merge(master, [show.copy(), dict(show, time="19:00"), dict(show, start="2026-12-08"), show.copy()]) == 3
    assert robot.dedupe(master) == 0


def test_queue_and_year_boundary():
    posts = [{"text": "January 19, 2027", "date": "2026-11-24"}, {"text": "2027-01-17", "date": "2026-11-25"}]
    assert robot.fair_queue([posts]) == posts[::-1]
    src = {"text": "20 декабря — 15 января 2027"}
    assert robot.source_confirms_date({"date_quote": src["text"], "start": "2026-12-20", "end": "2027-01-15"}, src)
    assert not robot.source_confirms_date({"date_quote": "15 января 2027", "start": "2027-02-11"}, src)


def test_exhibition_requires_explicit_medium_and_city():
    from scraper.direct_feeds import exhibition
    row = dict(status="current", title="Из материи сновидений", url="https://ewert.ru/exhibition/test/",
               dates={"start": "2026-12-18 00:00:00", "end": "2027-01-24 23:59:59"},
               institution={"title": "Триумф", "city": [{"slug": "moscow"}]}, eventTypes=[{"slug": "exhibition"}],
               mediums=[{"slug": "videoart", "name": "Видеоарт"}, {"slug": "installation", "name": "Инсталляция"}])
    ev = exhibition(row)
    assert robot.valid(ev) and ev["cat"] == "media" and ev["end"] == "2027-01-24"
    assert not exhibition(dict(row, mediums=[{"slug": "painting", "name": "Живопись"}]))
    assert not exhibition(dict(row, institution={"city": [{"slug": "spb"}]}))


def test_match_exhibition_dates_across_sources():
    a = dict(title="Выставка «Космос»", city="Москва", cat="gallery", venue="Cube.Moscow",
             desc="Выставка резидентов галереи ЛУЧ", start="2026-11-22", end="2027-01-24")
    b = dict(a, title="Космос", start="2026-11-07", venue="Галерея ЛУЧ", desc="Видеоарт")
    assert robot.same_exhibition(a, b)
    assert not robot.same_exhibition(a, dict(b, venue="Галерея Север"))
    assert not robot.same_exhibition(a, dict(b, start="2027-02-01", end="2027-03-01"))
    assert not robot.same_exhibition(a, dict(b, cat="music"))
    assert not robot.same_exhibition(a, dict(b, city="Казань"))


def test_no_unrelated_evidence_or_wellness():
    assert not robot.fits_art_focus({"title": "Базар", "_art_evidence": "Ёлочный базар открыт с 12:00"})
    assert robot.outside_scope({"title": "Новогодний базар"})
    assert robot.outside_scope({"title": "Терапевтическая группа"})
    assert robot.fits_art_focus({"title": "Из материи сновидений", "_art_evidence": "Видеоарт, Инсталляция"})


def test_limit_stops_following_batches_without_ack(monkeypatch):
    calls = []
    class Limited:
        status_code = 429
    monkeypatch.setattr(robot, "_paused", False)
    monkeypatch.setattr(robot, "_cf_usage", dict(robot._cf_usage))
    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", "0" * 32)
    monkeypatch.setenv("CLOUDFLARE_API_TOKEN", "test")
    monkeypatch.setenv("RADAR_AI_PROVIDER", "cloudflare")
    monkeypatch.setattr(robot.requests, "post", lambda *a, **k: calls.append(1) or Limited())
    rows = [dict(key=f"tg:v2:channel/{i}", text="13 января 2027", srcName="channel", url="https://example.org")
            for i in range(12)]
    state = {"seen": [], "pages": {}}
    assert robot.process_queue({"ru": [rows]}, state, []) == 0
    assert calls == [1] and state["seen"] == []


def test_venue_schedule_does_not_invent_show_days():
    from scraper.direct_feeds import schedule_event
    row = {"Type": "Performance", "Name": "Мотылек", "Url": "/performance/show/#tracking",
           "Notice": {"Place": {"Url": "/spb/theatre/black-box/", "Name": "Black Box"}},
           "ScheduleInfo": {"TimeZoneOffset": "+03:00", "MinScheduleDate": "2027-01-23T19:00:00",
                            "MaxScheduleDate": "2027-02-27T17:00:00"},
           "Genres": {"Links": [{"ShortName": "contemp_dance", "Name": "Современный танец"}]}}
    assert schedule_event(row, "msk") is None
    assert schedule_event(dict(row, IsItemFromAnotherCity=True), "spb") is None
    show = schedule_event(row, "spb")
    assert robot.valid(show) and show["start"] == "2027-01-23" and show["time"] == "19:00"
    assert show["city"] == "Санкт-Петербург" and show["end"] is None
    assert "#" not in show["src"]


def test_structured_calendar_checks_location_status_and_topic():
    import json
    src = {"city": "Москва", "region": "ru", "url": "https://example.org/program"}
    event = {"@type": "MusicEvent", "name": "Электроакустическая музыка", "url": "/show",
             "location": {"name": "Зал", "address": {"addressLocality": "Москва"}},
             "startDate": "2027-02-20T20:00:00+03:00", "eventStatus": "https://schema.org/EventScheduled"}
    def parse(row):
        data = json.dumps({"@graph": [row]})
        return list(robot.structured_events('<script type="application/ld+json">' + data + '</script>', src))
    rows = parse(event)
    assert len(rows) == 1 and robot.valid(rows[0]) and rows[0]["time"] == "20:00"
    assert not parse(dict(event, eventStatus="EventCancelled"))
    assert not parse(dict(event, name="Классическая музыка"))
    assert not parse(dict(event, url="https://other.invalid/"))
    src["city"] = "Казань"
    assert not parse(event)


def test_compact_feed_calendar_matches_legacy(tmp_path, monkeypatch):
    import urllib.parse
    monkeypatch.setattr(robot, "SITE", tmp_path / "site")
    monkeypatch.setattr(robot, "EVENTS_FILE", tmp_path / "events.json")
    monkeypatch.setenv("AFISHA_IMAGES", "0")
    monkeypatch.setattr(robot, "editor_rules", lambda: {"events": [], "pin": [], "hide": [], "reviewed": {}})
    robot.save_json(robot.EVENTS_FILE, [{"id": "test-show", "title": "Новая музыка", "region": "ru", "city": "Москва",
                       "cat": "music", "start": "2027-01-13", "time": "19:00", "src": "https://example.org/"}])
    robot.build()
    old = robot.load_json(robot.SITE / "data/events.json", {})["events"][0]
    new = robot.load_json(robot.SITE / "data/listings.json", {})["events"][0]
    assert new["id"] == old["id"] and "gcal" not in new
    assert new["calDates"] == urllib.parse.parse_qs(urllib.parse.urlsplit(old["gcal"]).query)["dates"][0]


def test_plain_announcement_near_new_year():
    text = "13 января в 19:30 на Новой сцене Александринского театра экспериментальный спектакль «Поток света»"
    post = dict(key="tg:v2:venue/1", date="2026-11-25", text=text, srcName="Telegram", url="https://t.me/venue/1")
    show = robot.plain_event(post)
    assert robot.valid(show) and (show["start"], show["city"], show["cat"]) == ("2027-01-13", "Санкт-Петербург", "theatre")
    for wrong in [text.replace("января", "января 2026"), text + " и 20 января", text + " в Москве",
                  text + " практика йоги", text.replace("19:30", "вечером"), text.replace("января", "февраля 2025")]:
        assert robot.plain_event(dict(post, text=wrong)) is None


def test_use_reserve_only_on_failure(monkeypatch):
    src = dict(url="https://primary.invalid/", fallback="https://backup.invalid/")
    def fetch(target, state):
        if target["url"] == src["url"]:
            raise robot.requests.HTTPError()
        return [target["url"]]
    monkeypatch.setattr(robot, "fetch_page", fetch)
    assert robot.read_endpoint("pages", src, {}, set()) == ([src["fallback"]], src["fallback"])
    monkeypatch.setattr(robot, "fetch_page", lambda *a: [])
    assert robot.read_endpoint("pages", src, {}, set()) == ([], None)


def test_partial_response_and_resume(tmp_path, monkeypatch):
    path = tmp_path / "pending.json"
    posts = [dict(key=f"tg:v2:venue/{n}", text="Концерт 4 декабря в 19:30", date="2026-11-25",
                  url=f"https://t.me/venue/{n}", srcName="Telegram", img="not cached") for n in (1, 2)]
    done = set()
    monkeypatch.setattr(robot, "_paused", False)
    monkeypatch.setattr(robot, "call_llm", lambda _: [{"src_index": 0, "title": "", "skip": True}])
    assert robot.extract(posts, "ru", done) == []
    assert done == {posts[0]["key"]}
    assert robot.save_pending({"ru": [posts]}, done, path) == 1
    pool = {"ru": []}
    assert robot.restore_pending(pool, done, {"venue"}, path) == 1
    assert pool["ru"][0][0]["key"] == posts[1]["key"] and "img" not in pool["ru"][0][0]
    assert robot.restore_pending(pool, done, {"venue"}, path) == 0
    monkeypatch.setattr(robot, "call_llm", lambda _: [])
    assert robot.extract(posts, "ru", done) == [] and done == {posts[0]["key"]}
    monkeypatch.setattr(robot, "TODAY", dt.date(2027, 1, 20))
    assert robot.restore_pending({"ru": []}, done, {"venue"}, path) == 0


def test_world_announcement_needs_real_location():
    from scraper.direct_feeds import announcement
    url = "https://www.e-flux.com/announcements/6785865/sound-always-alive"
    row = {"@type": "Event", "name": "Sound Always Alive", "description": "An international sound art exhibition",
           "startDate": "2026-12-10", "endDate": "2027-03-21", "url": url,
           "location": {"name": "SeMA", "address": {"addressLocality": "Seoul", "addressCountry": "South Korea"}}}
    event = announcement(row, url)
    assert robot.valid(event) and event["city"] == "Сеул" and event["cat"] == "soundart"
    assert not announcement(dict(row, eventStatus="EventCancelled"), url)
    row["location"]["address"]["addressCountry"] = "France"
    assert not announcement(row, url)


def test_festival_program_and_opening_stay_separate():
    from scraper.direct_feeds import festival_program
    page = ("С 15 февраля по 15 марта 2027 года в Москве состоится фестиваль электроакустической музыки. "
            "Программа → 15 февраля · 20:00 Открытие фестиваля «Биомеханика» Рахманиновский зал Московской консерватории "
            "→ 3 марта · 19:00 Утраты и утешения Московский театр «Новая опера» им. Е. В. Колобова "
            "15 марта Закрытие фестиваля «Биомеханика» Рахманиновский зал Московской консерватории "
            "→ 19 марта Архив ДК Рассвет Партнёры")
    concerts = list(festival_program(page + page))
    assert [(e["start"], e["time"]) for e in concerts] == [
        ("2027-02-15", "20:00"), ("2027-03-03", "19:00"), ("2027-03-15", None)]
    parent = dict(id="festival", city="Москва", title="Фестиваль «Биомеханика»", cat="music",
                  start="2027-02-15", end="2027-03-15")
    master = [parent]
    assert robot.merge(master, concerts) == 3
    assert robot.merge(master, list(festival_program(page))) == 0
    assert robot.dedupe(master) == 0
    assert not list(festival_program(page.replace("2027 года", "")))


def test_museum_name_is_not_enough():
    card = dict(title="История мотоциклов", who="Музей современного искусства Эрарта")
    assert not robot.fits_art_focus(card)
    assert robot.fits_art_focus(dict(card, desc="Звуковая инсталляция"))


def test_local_http_api_batches_without_an_external_key():
    from scraper import local_api
    calls = []
    def classifier(texts):
        calls.append(len(texts))
        return [{"category": "music", "margin": 0.1} for _ in texts]
    result = local_api.classify([dict(text="Вечер электроакустики") for _ in range(97)], classifier)
    assert len(result) == 97 and calls == [48, 48, 1]
    with pytest.raises(ValueError):
        local_api.classify([dict(text="анонс")], lambda texts: [])


def test_e5_dates_and_replay(monkeypatch):
    from scraper import announcements as a
    posted = dt.date(2026, 11, 25)
    def days(text):
        return [d.isoformat() for d, _ in a.dates(text, posted)]
    assert days("8 января, 19:00, завтра") == ["2027-01-08", "2026-11-26"]
    assert days("January 8, 2026 or 09.01.27") == ["2026-01-08", "2027-01-09"]
    assert days("2025-12-30, 31 февраля 2027") == ["2025-12-30"]
    texts = ["8 января в 19:30 в Музее звука состоится концерт электроакустической музыки «Другая волна»",
             "Практика йоги 7 января", "Экспериментальный концерт 3 января 2025 года",
             "Выставка видеоарта 4 января в 19:00, билеты на сайте"]
    rows = [dict(key=f"tg:v2:venue/{i}", date=posted.isoformat(), text=text, srcName="Telegram", region="ru",
                 url=f"https://t.me/venue/{i}") for i, text in enumerate(texts)]
    fake = lambda items: [dict(category="music", margin=0.1) for _ in items]
    report, pending, events = a.analyze(robot, rows, [], fake)
    assert report["decisions"] == {"confirmed": 1, "wellness": 1, "expired": 1, "event_check": 1}
    assert pending == [rows[3]] and events[0]["city"] == "Санкт-Петербург"
    assert a.analyze(robot, rows, events, fake)[0]["decisions"]["existing"] == 1
    assert report["analyzed"] == 4 and len(report["outcomes"]) == 4
    with pytest.raises(ValueError):
        a.analyze(robot, rows, [], lambda batch: [])
    with pytest.raises(ValueError):
        a.analyze(robot, [rows[0], rows[0]], [], fake)


def announcement_sample(text, idx=1):
    return dict(region="ru", srcName="Telegram", url=f"https://t.me/venue/{idx}", key=f"tg:v2:venue/{idx}",
                date="2026-11-25", text=text)


def test_calendar_and_concert_blocks():
    from scraper import inference as inf
    assert inf.options(announcement_sample("S. Janashia 22-26 https://example.org/03.01.27")) == []
    assert inf.options(announcement_sample("до 22 января")) == []
    assert inf.options(announcement_sample("3 и 9 марта")) == ["2027-03-03", "2027-03-09"]
    assert inf.start_times("Время: 18:00 - 00:00") == {"18:00"}
    agenda = announcement_sample("Зима в ТОН-ЦЕНТРЕ ➖ До 27 декабря экскурсия ➖ 22 и 23 января — Концерт "
                                 "«Музыка перемен». Препарированный рояль. Начало в 20:00. ➖ 14 февраля балет")
    shows = inf.structured(agenda)
    assert [(ev["city"], ev["start"], ev["time"]) for ev in shows] == [
        ("Москва", "2027-01-22", "20:00"), ("Москва", "2027-01-23", "20:00")]
    text = "«Так не бывает. Бывает не так» В Челябинском музее изобразительных искусств выставка, инсталляция. 16.12.26 — 14.02.27"
    exhibition, = inf.structured(announcement_sample(text))
    assert (exhibition["city"], exhibition["start"], exhibition["end"]) == ("Челябинск", "2026-12-16", "2027-02-14")


def test_reject_unverified_model_fields():
    from scraper import inference as inf
    row = announcement_sample("8 января, 19:30–21:30 в Музее звука состоится концерт электроакустической музыки «Другая волна»")
    fields = ["Другая волна", "music", "Музей звука", "Санкт-Петербург", "2027-01-08", "19:30", "электроакустической музыки"]
    assert inf.verify(row, fields)["city"] == "Санкт-Петербург"
    for index, value in [(0, "Чужое событие"), (3, "Москва"), (4, "2028-01-08"), (5, "21:30")]:
        wrong = fields.copy()
        wrong[index] = value
        assert not inf.verify(row, wrong)


def test_combine_keeps_missing_and_unsupported_rows(monkeypatch, tmp_path):
    from scraper import inference as inf, local_api
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(robot, "DATA", tmp_path)
    monkeypatch.setattr(robot, "STATE_FILE", tmp_path / "state.json")
    monkeypatch.setattr(robot, "EVENTS_FILE", tmp_path / "events.json")
    rows = [announcement_sample("Всем привет", i) for i in range(3)]
    robot.save_json(inf.QUEUE, rows)
    robot.save_json(robot.STATE_FILE, {"seen": []})
    robot.save_json(robot.EVENTS_FILE, [])
    keys = [local_api.identity(row["key"]) for row in rows]
    robot.save_json(".answers/results-0.json", dict(snapshot=local_api.snapshot(rows), results={keys[0]: [], keys[1]: [[""]*7]}))
    inf.combine()
    assert robot.load_json(inf.QUEUE, None) == rows[1:]
    assert robot.load_json(robot.STATE_FILE, None)["seen"] == [rows[0]["key"]]
    report = robot.load_json(tmp_path / "inference.json", None)
    assert report["decisions"] == {"no_event": 1, "insufficient_evidence": 1, "retry": 1}
    assert inf.previous_decision(rows[1], report) == "insufficient_evidence"
    assert inf.previous_decision(dict(rows[1], text="Новое время"), report) is None
    assert inf.previous_decision(rows[2], report) is None
    assert report["pending_reasons"]["model_error"] == 1
    assert inf.content_digest(rows) != inf.content_digest([rows[0], dict(rows[1], date="2026-11-21"), rows[2]])


def test_day_and_genre_belong_to_event():
    from scraper import inference as inf
    row = announcement_sample("22 декабря в 19:00 открытие выставки. Для посетителей со 2 января 2027 года.")
    assert not inf.same_session(row, row["text"], "2027-01-02", "19:00")
    assert inf.same_session(row, row["text"], "2026-12-22", "19:00")
    assert inf.event_kind("performance", "Стили", "На концерте «Стили»") == "music"
    assert inf.event_kind("performance", "Alpha", "Импровизация и DJ-сет") == "club"


def test_compact_response_retry():
    from scraper import inference as inf
    class Response:
        ok = True
        def __init__(self, value):
            self.value = value
        def json(self):
            return {"content": self.value}
    class Model:
        calls = []
        def post(self, url, json, timeout):
            self.calls.append(json["grammar"])
            return Response("[[" if len(self.calls) == 1 else "[]")
    client = Model()
    assert inf.infer(client, announcement_sample("Вечер 8 января, 19:00")) == []
    assert len(client.calls) == 2 and "{0,55}" in client.calls[1]


def test_winzavod_requires_matching_dates():
    from bs4 import BeautifulSoup
    from scraper.direct_feeds import winzavod_event
    row = {"title": "[СБССВН]", "dates": {"start": "2026-12-09", "end": "2027-01-22"}}
    page = BeautifulSoup('<h2 class="exhibition-type__name">Сергей Колосов [СБССВН]</h2>'
                         '<div class="exhibition-type__date">09 декабря — 22 января 2027</div>'
                         '<div class="exhibition-type__point">FUTURO</div>'
                         '<p>Зеркала и дихроичная плёнка</p>', "html.parser")
    event = winzavod_event(row, page, "https://winzavod.ru/calendar/exhibitions/sbssvn/")
    assert event["start"] == "2026-12-09" and robot.valid(event)
    row["dates"]["end"] = "2027-01-23"
    assert not winzavod_event(row, page, "https://winzavod.ru/calendar/exhibitions/sbssvn/")


def test_edited_telegram_post_reopens_only_when_text_changes(monkeypatch):
    first = "В Музее звука состоится концерт электроакустической музыки 8 января в 19:30"
    class Page:
        text = ('<div class="tgme_widget_message" data-post="venue/7">'
                '<div class="tgme_widget_message_text">' + first + '</div></div>')
        def raise_for_status(self):
            pass
    page = Page()
    monkeypatch.setattr(robot.requests, "get", lambda *args, **kwargs: page)
    versions = {}
    post, = robot.fetch_telegram("venue", set(), scanned=versions)
    seen = {post["key"]}
    assert robot.fetch_telegram("venue", seen, versions=versions) == []
    page.text = page.text.replace("19:30", "20:00")
    new_versions = {}
    updated, = robot.fetch_telegram("venue", seen, versions=versions, scanned=new_versions)
    assert updated["key"] == post["key"] and updated["text"].endswith("20:00")
    assert robot.fetch_telegram("venue", seen, versions=new_versions) == []
    page.text = page.text.replace('20:00', '20:00<a href="https://venue.test/show/1?session=ignore"></a>')
    linked, = robot.fetch_telegram("venue", seen, versions=new_versions)
    assert linked["text"] == updated["text"]
    assert linked["refs"] == ["https://venue.test/show/1"]


def test_linked_program_without_posted_day():
    from scraper import announcements as a, evidence as e
    item = announcement_sample("Расписание. Концерт. Билеты на сайте.")
    item["refs"] = ["https://venue.test/show"]
    assert a.assess(robot, item, {"margin": -1}, {})[0] == "date_check"
    assert not a.NO_SHOW.search("перенесли гоголевский сюжет в наши дни")
    assert a.NO_SHOW.search("перенесли спектакль на 15 января")
    for link in ("http://venue.test/x", "https://venue.test.other/x", "https://name@venue.test/x", "https://venue.test/pay"):
        assert not e.address(link, {"venue.test"})
    assert e.address("https://venue.test/play?utm=1#about", {"venue.test"}) == "https://venue.test/play"


def test_program_matches_both_concert_sessions_but_not_sales_deadline():
    from scraper import evidence as e
    html = "<title>SOUND UP sense of senses</title>Дом Пашкова 14.02.2027 17:00 20:00 БИЛЕТЫ Музыка Дэвида Лэнга"
    item = announcement_sample("SOUND UP sense of senses. В 17:00 и 20:00. Купить до 11.02 в 23:59.")
    page = ("https://soundup.world/events/example", html)
    slots = list(e.page_events(item, page))
    assert [(s["start"], s["time"]) for s in slots] == [("2027-02-14", "17:00"), ("2027-02-14", "20:00")]
    assert not robot.same_event(*slots)
    assert not list(e.page_events(dict(item, text=item["text"]+" Концерт отменён"), page))


def test_primary_program_requires_matching_title_and_local_time():
    from scraper import evidence as e
    html = ('<title>transmediale | Open Range</title><time class="infoline" datetime="2027-01-29T12:00:00Z"></time>'
            '<li class="infoline location">silent green</li><ul class="infoline format">Performance</ul>digital art')
    page = ("https://transmediale.de/en/event/test", html)
    show, = e.page_events(announcement_sample("Open Range, Berlin"), page)
    assert (show["city"], show["start"], show["time"]) == ("Берлин", "2027-01-29", "13:00")
    assert not list(e.page_events(announcement_sample("Another title, Berlin"), page))


def test_merge_keeps_evidence_and_respects_other_performances():
    assert not robot.fits_art_focus({"title": "Новогодний музыкальный сюрприз"})
    assert robot.fits_art_focus({"title": "Фестиваль новой музыки"})
    base = dict(id="primary", start="2027-04-04", time="19:00", city="Москва", cat="music", venue="Камерный зал",
                title="Лаборатория Musica sacra nova: Île Thélème Ensemble", who="Île Thélème Ensemble", src="https://venue.test/item")
    other = dict(base, id="copy", title="Musica sacra nova: Île Thélème Ensemble", festival="Лаборатория Musica sacra nova",
                 time=None, _art_evidence="Студия новой музыки")
    events = [other, base, dict(base, id="evening", time="21:00")]
    assert robot.dedupe(events) == 1
    assert base["aliases"] == ["copy"] and robot.fits_art_focus(base)
    assert {e["time"] for e in events} == {"19:00", "21:00"}


def test_opera_calendar_anchors_year_and_weekday():
    from scraper import evidence as e
    sample = announcement_sample("19 и 20 января 2027 Вайнберг «Портрет» в Новой Опере. Эксперимент с искусственным интеллектом.")
    url = "https://novayaopera.ru/plays/opera/portret/"
    html = ('<title>Опера Портрет: купить билет</title> Портрет ближайшие ДАТЫ '
            '<div class="afisha-list-item-date-num">19.01</div><div class="afisha-list-item-date-num-desc">Вт 19.00</div>'
            '<div class="afisha-list-item-date-num">20.02</div><div class="afisha-list-item-date-num-desc">Сб 19.00</div>')
    assert [s["start"] for s in e.page_events(sample, (url, html))] == ["2027-01-19", "2027-02-20"]
    assert not list(e.page_events(sample, (url, html.replace("Вт", "Чт"))))


def test_cached_negative_can_be_resolved_by_source(monkeypatch, tmp_path):
    from scraper import inference as inf, evidence as e, local_api
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(robot, "DATA", tmp_path)
    monkeypatch.setattr(robot, "STATE_FILE", tmp_path / "state.json")
    monkeypatch.setattr(robot, "EVENTS_FILE", tmp_path / "events.json")
    row = announcement_sample("Программа фестиваля новой музыки")
    key = local_api.identity(row["key"])
    robot.save_json(inf.QUEUE, [row])
    robot.save_json(robot.STATE_FILE, {"seen": []})
    robot.save_json(robot.EVENTS_FILE, [])
    robot.save_json(tmp_path / "inference.json", dict(model=inf.MODEL, revision=inf.REV,
                    outcomes={key: "insufficient_evidence"}, fingerprints={key: inf.fingerprint(row)}))
    card = e.event("Вечер новой музыки", "music", "Камерный зал", "Москва", dt.date(2027, 1, 23),
                   "20:00", "https://venue.test/item", "Экспериментальная музыка")
    monkeypatch.setattr(e, "recover", lambda *args: ({key: [card]}, {key: {"state": "confirmed"}}))
    inf.combine(research=True)
    assert robot.load_json(inf.QUEUE, None) == []
    assert robot.load_json(tmp_path / "source_review.json", None)["outcomes"][key]["added"] == 1
    assert robot.load_json(robot.EVENTS_FILE, [])[0]["start"] == "2027-01-23"
