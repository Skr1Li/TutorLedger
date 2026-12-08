"""Rate history: a change applies from the 1st of the month it was made in (rates.py)."""
from datetime import date, datetime

import pytest

from test_app import client, login_as  # noqa: F401  (the fixture)
from test_sheets import ev
from tutorledger import jobs, rates
from tutorledger.calendar_sync import sync_calendar
from tutorledger.config import KYIV
from tutorledger.db import connect, init_db
from tutorledger.fake_google import FakeSheets
from tutorledger.ledger import load_lessons, month_bounds, month_report, save_mark


@pytest.fixture
def conn(tmp_path):
    path = tmp_path / "r.sqlite3"
    init_db(path)
    c = connect(path)
    c.execute("INSERT INTO users(email, name, calendar_id, rate_ind, rate_grp, share_pct) "
              "VALUES ('r@example.com', 'R', 'cal1', 250, 150, 50)")
    return c


def user(conn):
    return conn.execute("SELECT * FROM users").fetchone()


def test_no_history_uses_the_current_rates(conn):
    assert rates.for_month(conn, user(conn), 2026, 11) == rates.Rates(250, 150, 50)


def test_change_keeps_earlier_months_and_replaces_within_the_month(conn):
    assert rates.change(conn, user(conn), rates.Rates(300, 150, 50), date(2026, 12, 8), "admin@example.com")
    assert [m for m, _ in rates.timeline(conn, 1)] == ["", "2026-12"]
    assert rates.for_month(conn, user(conn), 2026, 11) == rates.Rates(250, 150, 50)
    assert rates.for_month(conn, user(conn), 2026, 12) == rates.Rates(300, 150, 50)
    assert rates.for_month(conn, user(conn), 2027, 3) == rates.Rates(300, 150, 50)
    assert user(conn)["rate_ind"] == 300
    # a second change in the same month replaces the first, the base stays
    assert rates.change(conn, user(conn), rates.Rates(320, 160, 40), date(2026, 12, 20), "admin@example.com")
    assert rates.timeline(conn, 1) == [("", rates.Rates(250, 150, 50)), ("2026-12", rates.Rates(320, 160, 40))]


def test_unchanged_numbers_write_no_history(conn):
    assert not rates.change(conn, user(conn), rates.Rates(250, 150, 50), date(2026, 12, 8), "a")
    assert rates.timeline(conn, 1) == []


def test_month_before_every_row_takes_the_earliest_row(conn):
    conn.execute("INSERT INTO rates(user_id, month, rate_ind, rate_grp, share_pct) VALUES (1, '2026-12', 300, 150, 50)")
    conn.execute("UPDATE users SET rate_ind=400")
    assert rates.for_month(conn, user(conn), 2026, 11) == rates.Rates(300, 150, 50)


def test_lessons_and_parent_price_follow_their_month(conn):
    g = FakeSheets()
    g.event_list = [ev("n1", "Учень А", 20, 15), ev("n2", "Учень Б та Учень В", 21, 16),
                    ev("d1", "Учень А", 3, 15, month=12), ev("d2", "Учень Б та Учень В", 4, 16, month=12)]
    sync_calendar(conn, user(conn), g, date(2026, 11, 28))
    for eid in ("n1", "n2", "d1", "d2"):
        save_mark(conn, 1, eid, status="done")
    rates.change(conn, user(conn), rates.Rates(300, 160, 40), date(2026, 12, 8), "a")

    def month(m):
        s, e = month_bounds(2026, m)
        return month_report(load_lessons(conn, user(conn), s, e), 2026, m)

    nov, dec = month(11), month(12)
    assert nov.earned == 250 + 2 * 150 and nov.revenue == 500 + 2 * 300
    assert dec.earned == 300 + 2 * 160 and dec.revenue == 500 + 2 * round(160 / 0.6)
    # a week shown across the month boundary: each lesson keeps its own month's rate
    both = load_lessons(conn, user(conn), date(2026, 11, 20), date(2026, 12, 5))
    assert {(l.event_id, l.rate) for l in both} == {("n1", 250), ("n2", 150), ("d1", 300), ("d2", 160)}


def test_own_price_of_a_student_wins_in_every_month(conn):
    g = FakeSheets()
    g.event_list = [ev("n1", "Учень А", 20, 15), ev("d1", "Учень А", 3, 15, month=12)]
    sync_calendar(conn, user(conn), g, date(2026, 11, 28))
    conn.execute("UPDATE titles SET price=275 WHERE user_id=1")
    rates.change(conn, user(conn), rates.Rates(300, 150, 50), date(2026, 12, 8), "a")
    got = load_lessons(conn, user(conn), date(2026, 11, 1), date(2027, 1, 1))
    assert {l.rate for l in got} == {275}



def test_admin_changes_rates_from_this_month(client, monkeypatch):
    """Through the admin form: November keeps its rate, so its payout stays settled."""
    monkeypatch.setattr(jobs, "kyiv_now", lambda: datetime(2026, 12, 8, 22, 0, tzinfo=KYIV))
    client.post("/api/mark", json={"event_id": "e1", "status": "done"})      # 1 h individual in November
    login_as(client, 1)
    client.post("/admin", data={"action": "payout", "user_id": "2", "ym": "2026-11", "amount": "250",
                                "paid_on": "2026-12-06"})
    form = {"action": "rates", "user_id": "2", "rate_ind": "300", "rate_grp": "150", "share_pct": "50",
            "back": "/admin/teacher/2?y=2026&m=11"}
    page = client.post("/admin", data=form).text
    assert "Нова ставка діє з 1 грудня 2026" in page
    assert "не виплачено" not in page and "частково" not in page             # November: 1 h × 250, paid 250
    assert "з грудня 2026" in page and "раніше" in page
    # the same numbers again: nothing new in the history
    page = client.post("/admin", data=form).text
    assert "Нова ставка діє з 1 грудня" not in page and "Збережено" in page


def test_sheet_report_names_the_rate_written_in(client, tmp_path):
    import json

    from tutorledger.db import connect as db_connect
    from tutorledger.sheets import SheetReport
    conn = db_connect(tmp_path / "tutorledger.sqlite3")
    month = {"month": "Грудень 2026", "total": 0, "planned": 0, "earned": 0, "first_half": 0, "first_half_planned": 0,
             "sheet": SheetReport(2026, 12, tab="Грудень", rate_changes=["інд. 250 → 300"]).as_dict()}
    conn.execute("INSERT INTO sync_log(user_id, kind, trigger, ok, summary) VALUES (2, 'sheet', 'manual', 1, ?)",
                 (json.dumps({"months": [month], "problems": []}),))
    assert "Ставку в таблиці змінено: інд. 250 → 300" in client.get("/sheet").text
