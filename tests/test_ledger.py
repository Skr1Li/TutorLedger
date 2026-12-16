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


def test_one_child_left_in_a_group_is_individual(conn):
    # only one child came and nobody else is paid → the lesson is individual for them (owner, 2026-12-14):
    # the teacher's individual rate, the individual parent price, the individual column
    user = sync(conn, [ev("p1", "Олег та Марко", 3, 18, 90), ev("g1", "Аня, Петро та Ліза", 4, 18, 90)])
    ids = {r["name"]: r["id"] for r in conn.execute("SELECT id, name FROM children")}
    save_mark(conn, user["id"], "p1", status="done", absent_child_ids=[ids["Марко"]])
    save_mark(conn, user["id"], "g1", status="done", absent_child_ids=[ids["Петро"], ids["Ліза"]])
    ls = lessons(conn, user)
    p1, g1 = ls["p1"], ls["g1"]
    assert p1.alone and not p1.paid_as_group and p1.is_group and p1.kind == "інд"
    assert p1.amount == 1.5 * 250 and p1.parent_amount == 1.5 * 500
    assert g1.alone and g1.amount == 1.5 * 250
    by = {c.name: c for c in month_report(list(ls.values()), 2026, 11).children}
    assert by["Олег"].hours_ind == 1.5 and by["Олег"].hours_grp == 0
    assert by["Аня"].amount == 1.5 * 250 and "Петро" not in by


def test_late_cancel_or_nobody_present_keeps_the_group_rate(conn):
    user = sync(conn, [ev("p1", "Олег та Марко", 3, 18, 90), ev("p2", "Аня та Петро", 4, 18, 90),
                       ev("p3", "Ліза та Тарас", 5, 18, 90), ev("p4", "Ніна та Ігор", 6, 18, 90)])
    ids = {r["name"]: r["id"] for r in conn.execute("SELECT id, name FROM children")}
    # the other child cancelled late (paid) — still a pair: the family who came pays no more because of it
    save_mark(conn, user["id"], "p1", status="done", absent_child_ids=[ids["Марко"]], late_child_ids=[ids["Марко"]])
    # nobody came, one of them cancelled late — not «one child left»
    save_mark(conn, user["id"], "p2", status="done", absent_child_ids=[ids["Аня"], ids["Петро"]],
              late_child_ids=[ids["Аня"]])
    # an admin price on the title still wins
    conn.execute("UPDATE titles SET price=400 WHERE title='Ніна та Ігор'")
    save_mark(conn, user["id"], "p4", status="done", absent_child_ids=[ids["Ігор"]])
    ls = lessons(conn, user)
    assert not ls["p1"].alone and ls["p1"].amount == 2 * 1.5 * 150 and ls["p1"].kind == "груп"
    assert not ls["p2"].alone and ls["p2"].amount == 1.5 * 150
    assert not ls["p3"].alone and ls["p3"].kind == "груп" and ls["p3"].rate == 150   # not marked yet
    assert ls["p4"].alone and ls["p4"].amount == 1.5 * 400


def test_previous_lesson_shows_each_childs_report(conn):
    from tutorledger.ledger import attach_previous, merge_children
    user = sync(conn, [ev("g1", "Олег та Марко", 3, 18, 90), ev("g2", "Олег та Марко", 10, 18, 90)])
    ids = {r["name"]: r["id"] for r in conn.execute("SELECT id, name FROM children")}
    save_mark(conn, user["id"], "g1", status="done", child_reports={ids["Олег"]: "Дроби — добре", ids["Марко"]: ""})
    ls = lessons(conn, user)
    attach_previous(conn, user, [ls["g2"]])
    assert [(m.name, m.report) for m in ls["g2"].prev.reports] == [("Олег", "Дроби — добре")]
    # merging a duplicate child keeps their reports
    dup = conn.execute("INSERT INTO children(user_id, name) VALUES (?, 'Олежка')", (user["id"],)).lastrowid
    conn.execute("UPDATE child_reports SET child_id=? WHERE child_id=?", (dup, ids["Олег"]))
    merge_children(conn, user["id"], dup, ids["Олег"])
    assert conn.execute("SELECT report FROM child_reports WHERE child_id=?", (ids["Олег"],)).fetchone()[0] == "Дроби — добре"


def test_merging_children_keeps_a_late_cancellation_paid(conn):
    from tutorledger.ledger import merge_children
    user = sync(conn, [ev("g1", "Тарас та Марко", 3, 18), ev("s1", "Олег", 4, 18)])
    ids = {r["name"]: r["id"] for r in conn.execute("SELECT id, name FROM children")}
    save_mark(conn, user["id"], "g1", status="done", absent_child_ids=[ids["Тарас"]], late_child_ids=[ids["Тарас"]])
    paid = lessons(conn, user)["g1"].amount
    merge_children(conn, user["id"], ids["Тарас"], ids["Олег"])
    after = lessons(conn, user)["g1"]
    assert {m.name: m.absent_late for m in after.members} == {"Олег": True, "Марко": False}
    assert after.amount == paid == 300                        # both children are paid, as before the merge
