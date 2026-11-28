from datetime import date

import pytest

from tutorledger.fake_google import FakeSheets
from tutorledger.calendar_sync import sync_calendar
from tutorledger.db import connect, init_db
from tutorledger.ledger import load_lessons, month_bounds, month_report, save_mark
from tutorledger.sheets import sync_month
from tutorledger.template import spreadsheet_body

TAB = "Листопад"


def ev(eid, title, day, hh, minutes=60, month=11, year=2026):
    # Київ у листопаді = UTC+2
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
        ev("e1", "Анна 8 клас", 3, 15),                      # інд, проведено
        ev("e2", "Дарина та Влада", 4, 16, 90),              # пара 1,5 год, Влада відсутня
        ev("e3", "Анна 8 клас", 20, 15),                     # інд, заплановано
        ev("e4", "Ірина (1,5 год)", 5, 17),                  # подія 1 год, рахувати 1,5
        ev("e5", "Анна 8 клас", 10, 15),                     # скасувала вчителька пізно — не оплачується
        ev("e7", "Анна 8 клас", 12, 15),                     # пізно скасував учень — оплачується
        ev("e6", "Пробне: Максим", 6, 12),                   # пробне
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
    # Таблиця за зразком: Анна вже є, решту застосунок має додати.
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
    assert by["Анна 8 клас"].amount == 500          # проведений + пізнє скасування учнем
    assert by["Анна 8 клас"].late_dates == [date(2026, 11, 12)]
    assert by["Анна 8 клас"].planned_amount == 250  # 20 листопада ще не позначено
    assert by["Дарина"].amount == 1.5 * 150
    assert "Влада" not in by                       # відсутня → не оплачується
    assert by["Ірина"].hours_ind == 1.5 and by["Ірина"].amount == 375
    assert rep.earned == 250 + 250 + 225 + 375 + 250      # + пробне інд. 1 год
    # частка школи 50% → батьки платять удвічі більше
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
    assert trial > darina > 2  # нових додано перед «Пробне»
    # 3 листопада: інд колонка дня 3 = I
    assert g.value(TAB, f"I{anna}") == 1
    # 20 листопада заплановано: день 20 → AK + 4*2 = AS; блакитний курсив
    assert g.value(TAB, f"AS{anna}") == 1 and g.cell(TAB, f"AS{anna}")["italic"]
    assert not g.cell(TAB, f"I{anna}").get("italic")
    # скасований 10 листопада — порожньо (день 10 інд = W)
    assert g.value(TAB, f"W{anna}") is None
    # пізнє скасування учнем 12 листопада (AA) — пишеться як звичайні години
    assert g.value(TAB, f"AA{anna}") == 1 and not g.cell(TAB, f"AA{anna}").get("italic")
    # пара 4 листопада (L = груп. колонка дня 4), Влада відсутня
    assert g.value(TAB, f"L{darina}") == 1.5
    vlada = find_row(g, "Коваль Влада")
    assert g.value(TAB, f"L{vlada}") is None
    # план: Анна інд = 3 уроки мінус скасований = 2; Влада — в плані 1,5 (з календаря)
    assert g.value(TAB, f"C{anna}") == 3
    assert g.value(TAB, f"D{vlada}") == 1.5
    # пробне 6 листопада → рядок «Пробне», інд колонка дня 6 = O
    assert g.value(TAB, f"O{trial}") == 1
    # формули підсумків у новому рядку на місці
    assert g.cell(TAB, f"BQ{darina}").get("f")
    assert not rep.conflicts


def test_manual_values_are_kept_and_rows_can_move(env):
    conn, g, ch = env
    user, ls = lessons(conn)
    sync_month(conn, g, user, "sheet123", ls, 2026, 11)
    anna = find_row(g, "Демченко Анна Петрівна")
    g.set(TAB, f"I{anna}", 2)          # людина вписала руками
    g.set(TAB, f"C{anna}", 10)         # ручний план
    # Переставляємо рядок Анни в інше місце: міняємо місцями з Дариною
    darina = find_row(g, "Петренко Дарина")
    cells = g.tab(TAB)["cells"]
    for c in range(0, 72):
        a, d = cells.pop((anna - 1, c), None), cells.pop((darina - 1, c), None)
        if a is not None:
            cells[(darina - 1, c)] = a
        if d is not None:
            cells[(anna - 1, c)] = d
    # Урок 20 числа проведено
    save_mark(conn, user["id"], "e3", status="done")
    user, ls = lessons(conn)
    rep = sync_month(conn, g, user, "sheet123", ls, 2026, 11)
    new_anna = find_row(g, "Демченко Анна Петрівна")
    assert new_anna == darina
    assert g.value(TAB, f"I{new_anna}") == 2        # ручне значення не чіпали
    assert g.value(TAB, f"C{new_anna}") == 10       # ручний план не чіпали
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
    # дати оновлено: E2 = 1 грудня
    from tutorledger.sheets import serial_to_date
    assert serial_to_date(g.value(dec, "E2")) == date(2026, 12, 1)
    assert serial_to_date(g.value(dec, "BO2")) == date(2026, 12, 31)
    # листопадові числа очищено, учні лишилися
    darina = None
    for (r, c), cell in g.tab(dec)["cells"].items():
        if c == 0 and cell.get("v") == "Петренко Дарина":
            darina = r + 1
    assert darina and g.value(dec, f"L{darina}") is None
    # 2 грудня, інд (G), заплановано
    anna = next(r + 1 for (r, c), cell in g.tab(dec)["cells"].items() if c == 0 and cell.get("v") == "Демченко Анна Петрівна")
    assert g.value(dec, f"G{anna}") == 1 and g.cell(dec, f"G{anna}")["italic"]
    # листопад не зачеплено
    assert g.value(TAB, f"I{find_row(g, 'Демченко Анна Петрівна')}") == 1


def test_missing_pib_reported(env):
    conn, g, ch = env
    conn.execute("UPDATE children SET full_name='' WHERE id=?", (ch["Ірина"],))
    user, ls = lessons(conn)
    rep = sync_month(conn, g, user, "sheet123", ls, 2026, 11)
    assert rep.missing_pib == ["Ірина"]
    assert "Шевченко Ірина" not in rep.inserted
