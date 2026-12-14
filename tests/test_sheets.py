from datetime import date

import pytest

from tutorledger.fake_google import FakeSheets
from tutorledger import rates
from tutorledger.calendar_sync import sync_calendar
from tutorledger.db import connect, init_db
from tutorledger.ledger import load_lessons, month_bounds, month_report, save_mark
from tutorledger.sheets import sync_month
from tutorledger.template import spreadsheet_body

TAB = "Листопад"


def ev(eid, title, day, hh, minutes=60, month=11, year=2026):
    # Kyiv in November = UTC+2
    h_utc = hh - 2
    start = f"{year}-{month:02d}-{day:02d}T{h_utc:02d}:00:00Z"
    end_min = h_utc * 60 + minutes
    end = f"{year}-{month:02d}-{day:02d}T{end_min // 60:02d}:{end_min % 60:02d}:00Z"
    return {"id": eid, "summary": title, "start": {"dateTime": start}, "end": {"dateTime": end}}


@pytest.fixture
def env(tmp_path):
    path = tmp_path / "t.sqlite3"
    init_db(path)
    conn = connect(path)
    conn.execute("INSERT INTO users(email, name, calendar_id, sheet_id) VALUES ('t@example.com','T','cal1','sheet123')")
    g = FakeSheets()
    g.event_list = [
        ev("e1", "Анна 8 клас", 3, 15),                      # individual, done
        ev("e2", "Дарина та Влада", 4, 16, 90),              # pair 1.5 h, Влада absent
        ev("e3", "Анна 8 клас", 20, 15),                     # individual, planned
        ev("e4", "Ірина (1,5 год)", 5, 17),                  # event is 1 h, count 1.5
        ev("e5", "Анна 8 клас", 10, 15),                     # cancelled late by the teacher — not paid
        ev("e7", "Анна 8 клас", 12, 15),                     # cancelled late by the student — paid
        ev("e6", "Пробне: Максим", 6, 12),                   # trial
    ]
    user = conn.execute("SELECT * FROM users").fetchone()
    sync_calendar(conn, user, g, date(2026, 11, 28))
    children = {r["name"]: r["id"] for r in conn.execute("SELECT * FROM children")}
    for name, pib, grade in [("Анна 8 клас", "Демченко Анна Петрівна", "8"), ("Дарина", "Петренко Дарина", "9"),
                             ("Влада", "Коваль Влада", "9"), ("Ірина", "Шевченко Ірина", "11"),
                             ("Максим", "Бондар Максим", "7")]:
        conn.execute("UPDATE children SET full_name=?, grade=? WHERE id=?", (pib, grade, children[name]))
    save_mark(conn, user["id"], "e1", status="done", topic="Дроби")
    save_mark(conn, user["id"], "e2", status="done", absent_child_ids=[children["Влада"]])
    save_mark(conn, user["id"], "e4", status="done")
    save_mark(conn, user["id"], "e5", status="cancelled", cancelled_by="tutor", late=True)
    save_mark(conn, user["id"], "e7", status="cancelled", cancelled_by="student", late=True)
    save_mark(conn, user["id"], "e6", status="done")
    # A sheet from the sample: Анна is already there, the app has to add the rest.
    g.create_spreadsheet(spreadsheet_body("Облік уроків", 2026, 11, [("Демченко Анна Петрівна", "8")], 250, 150))
    return conn, g, children


def lessons(conn, y=2026, m=11):
    user = conn.execute("SELECT * FROM users").fetchone()
    s, e = month_bounds(y, m)
    return user, load_lessons(conn, user, s, e)


def test_pay_rules(env):
    conn, g, ch = env
    user, ls = lessons(conn)
    rep = month_report(ls, 2026, 11)
    by = {c.name: c for c in rep.children}
    assert by["Анна 8 клас"].amount == 500          # done + late cancellation by the student
    assert by["Анна 8 клас"].late_dates == [date(2026, 11, 12)]
    assert by["Анна 8 клас"].planned_amount == 250  # 20 November is not marked yet
    assert by["Дарина"].amount == 1.5 * 250        # the other child absent: came alone → individual
    assert "Влада" not in by                       # absent → not paid
    assert by["Ірина"].hours_ind == 1.5 and by["Ірина"].amount == 375
    assert rep.earned == 250 + 250 + 375 + 375 + 250      # + trial, individual, 1 h
    # school share 50% → parents pay twice as much
    assert rep.revenue == rep.earned * 2 and rep.school == rep.earned
    assert rep.planned == 250


def find_row(g, name):
    for (r, c), cell in g.tab(TAB)["cells"].items():
        if c == 0 and cell.get("v") == name:
            return r + 1
    return None


def test_write_month(env):
    conn, g, ch = env
    user, ls = lessons(conn)
    rep = sync_month(conn, g, user, "sheet123", ls, 2026, 11)
    assert not rep.created_tab
    assert sorted(rep.inserted) == ["Коваль Влада", "Петренко Дарина", "Шевченко Ірина"]
    anna = find_row(g, "Демченко Анна Петрівна")
    darina = find_row(g, "Петренко Дарина")
    trial = find_row(g, "Пробне")
    assert trial > darina > 2  # new ones added before «Пробне»
    # 3 November: the individual column of day 3 = I
    assert g.value(TAB, f"I{anna}") == 1
    # 20 November planned: day 20 → AK + 4*2 = AS; blue italics
    assert g.value(TAB, f"AS{anna}") == 1 and g.cell(TAB, f"AS{anna}")["italic"]
    assert not g.cell(TAB, f"I{anna}").get("italic")
    # cancelled on 10 November — empty (day 10 individual = W)
    assert g.value(TAB, f"W{anna}") is None
    # late cancellation by the student on 12 November (AA) — written as normal hours
    assert g.value(TAB, f"AA{anna}") == 1 and not g.cell(TAB, f"AA{anna}").get("italic")
    # pair on 4 November, the other child absent: came alone → the individual column of day 4 (K), not L
    assert g.value(TAB, f"K{darina}") == 1.5 and g.value(TAB, f"L{darina}") is None
    vlada = find_row(g, "Коваль Влада")
    assert g.value(TAB, f"L{vlada}") is None
    # plan: Анна individual = 3 lessons minus the cancelled one = 2; Влада — 1.5 in the plan (from the calendar)
    assert g.value(TAB, f"C{anna}") == 3
    assert g.value(TAB, f"D{vlada}") == 1.5
    assert g.value(TAB, f"D{darina}") == 1.5 and g.value(TAB, f"C{darina}") is None   # the plan was a pair
    # trial on 6 November → the «Пробне» row, individual column of day 6 = O
    assert g.value(TAB, f"O{trial}") == 1
    # total formulas in the new row are in place
    assert g.cell(TAB, f"BQ{darina}").get("f")
    assert not rep.conflicts


def test_manual_values_are_kept_and_rows_can_move(env):
    conn, g, ch = env
    user, ls = lessons(conn)
    sync_month(conn, g, user, "sheet123", ls, 2026, 11)
    anna = find_row(g, "Демченко Анна Петрівна")
    g.set(TAB, f"I{anna}", 2)          # typed in by a person
    g.set(TAB, f"C{anna}", 10)         # manual plan
    # Move Анна's row elsewhere: swap it with Дарина's
    darina = find_row(g, "Петренко Дарина")
    cells = g.tab(TAB)["cells"]
    for c in range(0, 72):
        a, d = cells.pop((anna - 1, c), None), cells.pop((darina - 1, c), None)
        if a is not None:
            cells[(darina - 1, c)] = a
        if d is not None:
            cells[(anna - 1, c)] = d
    # The lesson on the 20th is done
    save_mark(conn, user["id"], "e3", status="done")
    user, ls = lessons(conn)
    rep = sync_month(conn, g, user, "sheet123", ls, 2026, 11)
    new_anna = find_row(g, "Демченко Анна Петрівна")
    assert new_anna == darina
    assert g.value(TAB, f"I{new_anna}") == 2        # the manual value was not touched
    assert g.value(TAB, f"C{new_anna}") == 10       # the manual plan was not touched
    assert g.value(TAB, f"AS{new_anna}") == 1 and not g.cell(TAB, f"AS{new_anna}")["italic"]
    assert len(rep.conflicts) == 2


def test_cancel_clears_own_cell(env):
    conn, g, ch = env
    user, ls = lessons(conn)
    sync_month(conn, g, user, "sheet123", ls, 2026, 11)
    anna = find_row(g, "Демченко Анна Петрівна")
    assert g.value(TAB, f"AS{anna}") == 1
    save_mark(conn, user["id"], "e3", status="cancelled", cancelled_by="student")
    user, ls = lessons(conn)
    sync_month(conn, g, user, "sheet123", ls, 2026, 11)
    assert g.value(TAB, f"AS{anna}") is None


def test_new_month_tab_is_copy(env):
    conn, g, ch = env
    user, ls = lessons(conn)
    sync_month(conn, g, user, "sheet123", ls, 2026, 11)
    g.event_list.append(ev("d1", "Анна 8 клас", 2, 15, month=12))
    sync_calendar(conn, user, g, date(2026, 11, 28))
    user, ls = lessons(conn, 2026, 12)
    rep = sync_month(conn, g, user, "sheet123", ls, 2026, 12)
    assert rep.created_tab and rep.tab == "Грудень"
    dec = "Грудень"
    # dates updated: E2 = 1 December
    from tutorledger.sheets import serial_to_date
    assert serial_to_date(g.value(dec, "E2")) == date(2026, 12, 1)
    assert serial_to_date(g.value(dec, "BO2")) == date(2026, 12, 31)
    # November numbers cleared, students kept
    darina = None
    for (r, c), cell in g.tab(dec)["cells"].items():
        if c == 0 and cell.get("v") == "Петренко Дарина":
            darina = r + 1
    assert darina and g.value(dec, f"L{darina}") is None
    # 2 December, individual (G), planned
    anna = next(r + 1 for (r, c), cell in g.tab(dec)["cells"].items() if c == 0 and cell.get("v") == "Демченко Анна Петрівна")
    assert g.value(dec, f"G{anna}") == 1 and g.cell(dec, f"G{anna}")["italic"]
    # November is untouched
    assert g.value(TAB, f"I{find_row(g, 'Демченко Анна Петрівна')}") == 1


def test_missing_pib_reported(env):
    conn, g, ch = env
    conn.execute("UPDATE children SET full_name='' WHERE id=?", (ch["Ірина"],))
    user, ls = lessons(conn)
    rep = sync_month(conn, g, user, "sheet123", ls, 2026, 11)
    assert rep.missing_pib == ["Ірина"]
    assert "Шевченко Ірина" not in rep.inserted


def test_planned_lessons_can_stay_out_of_the_sheet(env):
    conn, g, ch = env
    user, ls = lessons(conn)
    sync_month(conn, g, user, "sheet123", ls, 2026, 11)                 # with planned lessons (the default)
    row = find_row(g, next(x for x in ls if x.event_id == "e3").members[0].full_name)
    assert g.value(TAB, f"AS{row}") == 1                                  # 20 November, planned
    rep = sync_month(conn, g, user, "sheet123", ls, 2026, 11, planned=False)
    assert g.value(TAB, f"AS{row}") is None and not g.cell(TAB, f"AS{row}").get("italic")   # ours → cleared
    assert g.value(TAB, f"I{row}") == 1 and g.value(TAB, f"AA{row}") == 1   # done and paid late cancellations stay
    assert g.value(TAB, f"C{row}") == 3                                   # the plan still counts the whole month
    assert not rep.conflicts
    g.set(TAB, f"AS{row}", 1)                                             # typed in by a person: left alone
    sync_month(conn, g, user, "sheet123", ls, 2026, 11, planned=False)
    assert g.value(TAB, f"AS{row}") == 1


RATE_CELLS = ("BV5", "BW5", "BX5", "BY5")      # «Оплата заняття»: інд, груп for 1–15, then for 16–31


def test_month_rates_go_into_the_sheet(env):
    conn, g, _ = env
    user = conn.execute("SELECT * FROM users").fetchone()
    rates.change(conn, user, rates.Rates(300, 160, 50), date(2026, 11, 20), "admin@example.com")
    user, ls = lessons(conn)
    rep = sync_month(conn, g, user, "sheet123", ls, 2026, 11)
    assert [g.value(TAB, a) for a in RATE_CELLS] == [300, 160, 300, 160]
    assert rep.rate_changes == ["інд. 250 → 300", "груп. 150 → 160"]
    assert not [w for w in rep.warnings if "ставка" in w]
    assert sync_month(conn, g, user, "sheet123", ls, 2026, 11).rate_changes == []


def test_rate_cell_with_a_formula_or_empty_is_left_alone(env):
    conn, g, _ = env
    g.tab(TAB)["cells"][(4, 75)] = {"f": "=BV5", "v": 250}          # BX5 copies the first half's rate
    g.tab(TAB)["cells"][(4, 76)] = {}                                # BY5 empty
    user = conn.execute("SELECT * FROM users").fetchone()
    rates.change(conn, user, rates.Rates(300, 150, 50), date(2026, 11, 20), "admin@example.com")
    user, ls = lessons(conn)
    rep = sync_month(conn, g, user, "sheet123", ls, 2026, 11)
    assert g.value(TAB, "BV5") == 300 and g.cell(TAB, "BX5").get("f") == "=BV5" and g.value(TAB, "BY5") is None
    assert rep.rate_changes == ["інд. 250 → 300"]
    # the fake does not evaluate formulas; the point is that the second half is checked too
    assert [w for w in rep.warnings if "ставка" in w] == ["У таблиці ставка інд. (16–31) 0, у журналі 300"]
