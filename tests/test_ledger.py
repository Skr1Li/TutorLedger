from datetime import date

import pytest

from test_sheets import ev
from tutorledger.calendar_sync import sync_calendar
from tutorledger.db import connect, init_db
from tutorledger.fake_google import FakeSheets
from tutorledger.ledger import load_lessons, month_bounds, month_report, save_mark


@pytest.fixture
def conn(tmp_path):
    path = tmp_path / "t.sqlite3"
    init_db(path)
    conn = connect(path)
    conn.execute("INSERT INTO users(email, name, calendar_id) VALUES ('t@example.com','T','cal1')")
    return conn


def sync(conn, events):
    g = FakeSheets()
    g.event_list = events
    user = conn.execute("SELECT * FROM users").fetchone()
    sync_calendar(conn, user, g, date(2026, 11, 28))
    return user


def lessons(conn, user):
    s, e = month_bounds(2026, 11)
    return {l.event_id: l for l in load_lessons(conn, user, s, e)}


def test_group_lesson_counts_by_calendar_time(conn):
    # 1.5 h group of three at 150 UAH per child-hour = 675, even if a bracket says a child stayed longer
    user = sync(conn, [ev("g1", "Олег, Марко, Ліза та Тарас(2 години)", 3, 18, 90),
                       ev("g2", "Олег, Марко та Тарас", 4, 18, 90)])
    # a title created before the parser fix still has the bracket stored as the last child's hours
    conn.execute("UPDATE title_members SET hours=2 WHERE child_id=(SELECT id FROM children WHERE name='Тарас')")
    for eid in ("g1", "g2"):
        save_mark(conn, user["id"], eid, status="done")
    ls = lessons(conn, user)
    assert [m.hours for m in ls["g2"].members] == [1.5, 1.5, 1.5]
    assert ls["g2"].amount == 675
    assert ls["g1"].amount == 4 * 1.5 * 150
    rep = month_report(list(ls.values()), 2026, 11)
    assert {c.name: c.hours_grp for c in rep.children}["Тарас"] == 3


def test_child_can_leave_a_group_early(conn):
    # brackets on a child in a group title are that child's hours, also on the last one
    user = sync(conn, [ev("g1", "Аня (1 год), Петро", 3, 18, 90), ev("g2", "Аня, Петро (1год)", 4, 18, 90)])
    ls = lessons(conn, user)
    assert [m.hours for m in ls["g1"].members] == [1, 1.5]
    assert [m.hours for m in ls["g2"].members] == [1.5, 1]
