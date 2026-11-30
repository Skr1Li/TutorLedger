from datetime import date

from tutorledger.calendar_sync import sync_calendar
from tutorledger.calendars import classify, save_user_calendars, user_calendars
from tutorledger.db import connect, init_db
from tutorledger.fake_google import FakeSheets

from test_sheets import ev

CALS = [
    {"id": "me@gmail.com", "summary": "me@gmail.com", "primary": True, "accessRole": "owner"},
    {"id": "fam", "summary": "Сім'я", "accessRole": "owner"},
    {"id": "c1", "summary": "Пані Людмила - вчитель математики", "accessRole": "writer"},
    {"id": "c2", "summary": "Пан Роман - вчитель англійської", "accessRole": "writer"},
    {"id": "c3", "summary": "Підготовка до ДПА з математики 7-9 клас", "accessRole": "reader"},
]


def test_classify_school_and_personal():
    school, other, suggested = classify(CALS, "Людмила Іваненко")
    assert [c["id"] for c in school][0] == "c1"            # own one first
    assert {c["id"] for c in school} == {"c1", "c2", "c3"}
    assert {c["id"] for c in other} == {"me@gmail.com", "fam"}
    assert suggested == {"c1"}


def test_sync_several_calendars(tmp_path):
    init_db(tmp_path / "t.db")
    conn = connect(tmp_path / "t.db")
    conn.execute("INSERT INTO users(email) VALUES ('t@example.com')")
    save_user_calendars(conn, 1, [{"id": "c1", "name": "Пані Людмила"}, {"id": "c3", "name": "ДПА"}])
    user = conn.execute("SELECT * FROM users").fetchone()
    assert [c["id"] for c in user_calendars(user)] == ["c1", "c3"] and user["calendar_id"] == "c1"
    g = FakeSheets()
    e1, e2, e3 = ev("a", "Анна 8 клас", 3, 15), ev("b", "ДПА група", 4, 16), ev("c", "Особисте", 5, 10)
    e1["_cal"], e2["_cal"], e3["_cal"] = "c1", "c3", "fam"
    g.event_list = [e1, e2, e3]
    res = sync_calendar(conn, user, g, date(2026, 11, 28))
    assert res["total"] == 2
    titles = {r["title"] for r in conn.execute("SELECT title FROM events")}
    assert titles == {"Анна 8 клас", "ДПА група"}          # the personal calendar was not read
