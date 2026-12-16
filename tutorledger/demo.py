"""Demo mode for local checks without Google: test lessons and an in-memory sheet.

Enabled only by `tutorledger demo` (listens on 127.0.0.1 only, separate database).
All names, phone numbers and payout details here are made up.
"""
from __future__ import annotations

import json
import random
import sqlite3
from datetime import date, datetime, time, timedelta, timezone

from .calendar_sync import sync_calendar, sync_window
from .config import KYIV
from .fake_google import FakeSheets
from .ledger import add_months, save_mark
from .rates import month_key
from .stats import write_details
from .template import spreadsheet_body

FAKE = FakeSheets()
SHEET_ID = "demo-sheet"
TUTOR_EMAIL = "teacher1.demo@gmail.com"
TUTOR2_EMAIL = "teacher2.demo@gmail.com"
ADMIN_EMAIL = "admin.demo@gmail.com"

MEET = "https://meet.google.com/abc-demo-xyz"
MIRO = "https://miro.com/app/board/demo-board/"
ONLINE = {"Ірина (1,5 год)", "Давід, Поліна та Богдан", "Єва (1,5 год)"}
OFFLINE = {"Анна 8 клас": "Кабінет 2", "Ярина та Орися": "Кабінет 2", "Макар": "Кабінет 1",
           "Пробне: Олег": "Кабінет 1", "Софія 10 клас": "Кабінет 3", "Максим і Тарас": "Кабінет 3",
           "Пробне: Ліза": "Кабінет 3"}

# calendar → weekday (0 = Mon) → (hour, minutes, duration in min, event title)
SCHEDULES = {
    "cal1": {
        0: [(15, 30, 60, "Анна 8 клас"), (17, 0, 60, "Ярина та Орися")],
        1: [(16, 0, 60, "Ірина (1,5 год)"), (18, 0, 90, "Давід, Поліна та Богдан")],
        2: [(15, 30, 60, "Анна 8 клас"), (17, 0, 60, "Макар")],
        3: [(17, 0, 60, "Ярина та Орися"), (18, 0, 90, "Давід, Поліна та Богдан")],
        4: [(15, 0, 60, "Аня 8 клас"), (16, 30, 60, "Ірина (1,5 год)")],
        5: [(11, 0, 60, "Макар"), (12, 30, 60, "Пробне: Олег")],
        6: [],
    },
    "cal2": {
        0: [(14, 0, 60, "Софія 10 клас"), (16, 0, 60, "Максим і Тарас")],
        1: [],
        2: [(14, 0, 60, "Софія 10 клас"), (18, 30, 60, "Єва (1,5 год)")],
        3: [(16, 0, 60, "Максим і Тарас")],
        4: [(17, 0, 60, "Пробне: Ліза"), (18, 30, 60, "Єва (1,5 год)")],
        5: [],
        6: [],
    },
}
PIB = {
    "Анна 8 клас": ("Демченко Анна Петрівна", "8"),
    "Ярина": ("Петренко Ярина Олегівна", "9"),
    "Орися": ("Коваль Орися Ігорівна", "9"),
    "Ірина": ("Шевченко Ірина Василівна", "11"),
    "Давід": ("Захарченко Давід Андрійович", "7"),
    "Поліна": ("Білоус Поліна Сергіївна", "7"),
    "Олег": ("Бондар Олег Миколайович", "6"),
    "Софія 10 клас": ("Мельник Софія Ігорівна", "10"),
    "Максим": ("Ткаченко Максим Олегович", "9"),
    "Тарас": ("Кравець Тарас Андрійович", "9"),
    "Єва": ("Савчук Єва Петрівна", "11"),
    "Ліза": ("Олійник Єлизавета Сергіївна", "8"),
    # «Богдан», «Макар» and «Аня 8 клас» have no full name — so the warning is visible
}
TOPICS = ["Дроби", "Рівняння", "Відсотки", "Подібність трикутників", "Квадратні рівняння",
          "Площі фігур", "Степені", "Системи рівнянь", "Функції", "Підготовка до НМТ"]
HOMEWORK = ["№ 214–218", "Картки 3, 5", "Тест НМТ, варіант 4", "№ 301, 305, 309", "Повторити формули", ""]
NEXT = ["Розв'язати задачі на рух", "Перевірити ДЗ і продовжити тему", "Пробний тест", "Нова тема", ""]


def _utc(d: date, h: int, m: int) -> datetime:
    return datetime.combine(d, time(h, m), KYIV).astimezone(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _event(eid: str, title: str, start: datetime, minutes: int, cal: str) -> dict:
    ev = {"id": eid, "summary": title, "_cal": cal,
          "start": {"dateTime": _iso(start)}, "end": {"dateTime": _iso(start + timedelta(minutes=minutes))}}
    if title in ONLINE:
        ev["hangoutLink"] = MEET
        ev["description"] = f"Дошка: {MIRO}"
    elif title in OFFLINE:
        ev["location"] = OFFLINE[title]
    return ev


def build_events(today: date) -> list[dict]:
    start, end = sync_window(today)
    events = []
    for cal, weekly in SCHEDULES.items():
        d = start
        while d < end:
            for h, m, minutes, title in weekly[d.weekday()]:
                events.append(_event(f"{cal}-{d.isoformat()}-{h:02d}{m:02d}", title, _utc(d, h, m), minutes, cal))
            d += timedelta(days=1)
    # A few lessons today from the current time — so the "first today" card works.
    now = datetime.now(KYIV)
    for i, title in enumerate(["Анна 8 клас", "Ірина (1,5 год)"]):
        s = (now + timedelta(hours=1 + i * 2)).replace(minute=0, second=0, microsecond=0)
        if s.date() == today:
            events.append(_event(f"cal1-today-{i}", title, s.astimezone(timezone.utc), 60, "cal1"))
    return events


def _calendars() -> list[dict]:
    return [
        {"id": "primary", "summary": "Мій календар", "primary": True, "backgroundColor": "#9e69af"},
        {"id": "cal1", "summary": "Пані Людмила - вчитель математики", "backgroundColor": "#4f7cac"},
        {"id": "cal2", "summary": "Уроки (вчитель 2)", "backgroundColor": "#2c9c9c"},
    ]


def seed(conn: sqlite3.Connection, today: date, secret: str, teachers: int = 2) -> None:
    FAKE.calendars_list = _calendars()
    FAKE.event_list = build_events(today)
    if conn.execute("SELECT 1 FROM users LIMIT 1").fetchone():
        # events of extra teachers (--teachers) are generated the same way every time — otherwise sync would "remove" them
        for r in conn.execute("SELECT calendar_id FROM users WHERE calendar_id LIKE 'demo-t%'"):
            FAKE.event_list += _extra_events(int(r["calendar_id"][6:]), today)
        _ensure_sheet(conn, today)
        return
    for email, role in [(TUTOR_EMAIL, "tutor"), (TUTOR2_EMAIL, "tutor"), (ADMIN_EMAIL, "admin")]:
        conn.execute("INSERT INTO allowlist(email, role) VALUES (?, ?)", (email, role))
    conn.execute(
        "INSERT INTO users(email, name, role, refresh_token, calendar_id, calendar_name) "
        "VALUES (?, 'Вчитель (демо)', 'tutor', 'demo', 'cal1', 'Пані Людмила - вчитель математики')",
        (TUTOR_EMAIL,),
    )
    conn.execute(
        "INSERT INTO users(email, name, role, refresh_token, calendar_id, calendar_name, rate_ind, rate_grp, share_pct) "
        "VALUES (?, 'Вчитель 2 (демо)', 'tutor', 'demo', 'cal2', 'Уроки (вчитель 2)', 280, 160, 45)",
        (TUTOR2_EMAIL,),
    )
    conn.execute(
        "INSERT INTO users(email, name, role, refresh_token) VALUES (?, 'Адміністратор (демо)', 'admin', 'demo')",
        (ADMIN_EMAIL,),
    )
    # rate history: teacher 2 got a raise this month, so last month is still paid at the old rates (rates.py)
    t2 = conn.execute("SELECT id FROM users WHERE email=?", (TUTOR2_EMAIL,)).fetchone()["id"]
    conn.executemany("INSERT INTO rates(user_id, month, rate_ind, rate_grp, share_pct) VALUES (?,?,?,?,?)",
                     [(t2, "", 250, 150, 45), (t2, month_key(today.year, today.month), 280, 160, 45)])
    for email in (TUTOR_EMAIL, TUTOR2_EMAIL):
        user = conn.execute("SELECT * FROM users WHERE email=?", (email,)).fetchone()
        sync_calendar(conn, user, FAKE, today)
        _fill_children(conn, user["id"])
        _mark_past(conn, user["id"], today)

    t1 = conn.execute("SELECT id FROM users WHERE email=?", (TUTOR_EMAIL,)).fetchone()["id"]
    t2 = conn.execute("SELECT id FROM users WHERE email=?", (TUTOR2_EMAIL,)).fetchone()["id"]
    # Ліза became a regular student after her trial — for the conversion stats
    conn.execute("UPDATE children SET status='regular', goals='Підтягнути алгебру' WHERE name='Ліза'")
    conn.execute("UPDATE children SET level='Слабка база з дробів', goals='Не відставати від класу', contacts=? "
                 "WHERE name='Олег'", (json.dumps([{"who": "Мама", "name": "Ірина", "phone": "050 000 00 01",
                                                   "viber": "050 000 00 01"}], ensure_ascii=False),))
    # Payouts for the previous month: the first teacher in full, the second in part
    py, pm = add_months(today.year, today.month, -1)
    from .stats import payroll
    for uid, part in ((t1, 1.0), (t2, 0.6)):
        u = conn.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
        amount = round(payroll(conn, u, py, pm).accrued * part, 2)
        if amount:
            conn.execute(
                "INSERT INTO payouts(user_id, year, month, amount, paid_on, method, note, created_by) "
                "VALUES (?,?,?,?,?,?,?,?)",
                (uid, py, pm, amount, date(today.year, today.month, 5).isoformat(), "картка",
                 "" if part == 1 else "аванс", ADMIN_EMAIL))
    conn.execute("UPDATE users SET payout_details=? WHERE id=?", (write_details(secret, {
        "recipient": "Вчитель Демо", "iban": "UA000000000000000000000000000", "card": "0000 0000 0000 1234",
        "bank": "Тестовий банк", "tax_id": "", "note": "вигадані дані для демо"}), t1))
    # Subjects: the first teacher teaches two, so the subject choices show up in the demo
    for name in ("Математика", "Фізика", "Англійська мова"):
        conn.execute("INSERT INTO subjects(name) VALUES (?)", (name,))
    sid = {r["name"]: r["id"] for r in conn.execute("SELECT id, name FROM subjects")}
    conn.executemany("INSERT INTO teacher_subjects(user_id, subject_id, position) VALUES (?,?,?)",
                     [(t1, sid["Математика"], 0), (t1, sid["Фізика"], 1), (t2, sid["Математика"], 0)])
    conn.execute("UPDATE titles SET subject_id=? WHERE user_id=? AND title='Макар'", (sid["Фізика"], t1))
    for i in range(3, teachers + 1):
        _add_extra_teacher(conn, i, today)
    # The school's students: children with a full name. The second teacher also has Ярина, written as
    # «Яринка» with a shorter full name — a duplicate for the admin to merge on «Учні школи».
    dup = conn.execute("INSERT INTO children(user_id, name, full_name, grade) "
                         "VALUES (?, 'Яринка', 'Петренко Ярина', '9')", (t2,)).lastrowid
    title = conn.execute("SELECT id FROM titles WHERE user_id=? AND title='Максим і Тарас'", (t2,)).fetchone()
    if title:
        conn.execute("INSERT INTO title_members(title_id, child_id, position) VALUES (?,?,9)", (title["id"], dup))
    from . import school
    for r in conn.execute("SELECT id FROM children WHERE full_name<>'' ORDER BY id").fetchall():
        school.link(conn, r["id"])
    _seed_parent_payments(conn, today)
    _ensure_sheet(conn, today)


def _seed_parent_payments(conn: sqlite3.Connection, today: date) -> None:
    """Accounting from last month; of every four payers one paid all, one only last month, one a part, one nothing."""
    from . import payments
    py, pm = add_months(today.year, today.month, -1)
    payments.set_since(conn, py, pm)
    for i, p in enumerate(sorted(payments.overview(conn, today.year, today.month, today).payers, key=lambda p: p.child_id)):
        parts = {0: [p.before, p.charged], 1: [p.before], 2: [round(p.before / 2)], 3: []}[i % 4]
        for j, amount in enumerate(a for a in parts if a):
            payments.add_payment(conn, p.child_id, amount, date(today.year, today.month, min(3 + 7 * j, today.day)),
                                 payments.METHODS[i % 2], "", ADMIN_EMAIL)


# --- Many teachers (tutorledger demo --teachers 30): check how the UI copes with a large center ---------

EXTRA_FIRST = ["Олена", "Ірина", "Наталія", "Оксана", "Тетяна", "Світлана", "Юлія", "Мар'яна", "Катерина", "Анастасія",
               "Андрій", "Олександр", "Максим", "Дмитро", "Сергій", "Віктор", "Роман", "Ігор", "Павло", "Богдана"]
EXTRA_LAST = ["Коваленко", "Бондаренко", "Ткачук", "Мельничук", "Савченко", "Кравчук", "Олійник", "Шевчук", "Поліщук",
              "Литвин", "Гнатюк", "Петрук", "Мороз", "Руденко", "Лисенко", "Марченко", "Зінченко", "Гуменюк", "Кушнір"]
KIDS = ["Арсен", "Аліна", "Богдан", "Вероніка", "Гліб", "Дарія", "Євген", "Злата", "Ілля", "Каріна", "Кирило", "Лука",
        "Мирослава", "Назар", "Олеся", "Остап", "Поліна", "Ростислав", "Соломія", "Тимофій", "Уляна", "Устим", "Христина",
        "Яна", "Ярослав", "Марко", "Емілія", "Денис", "Софія", "Артем"]
KID_LAST = ["Гончаренко", "Демчук", "Ковальчук", "Лук'яненко", "Нестеренко", "Остапенко", "Пилипенко", "Романюк",
            "Сидоренко", "Тарасенко", "Федоренко", "Харченко", "Юрченко", "Яковенко", "Білик", "Вовк", "Гайдук"]
KID_MID_F = ["Андріївна", "Олегівна", "Сергіївна", "Ігорівна"]
KID_MID_M = ["Андрійович", "Олегович", "Сергійович", "Ігорович"]
GIRLS = {"Аліна", "Вероніка", "Дарія", "Злата", "Каріна", "Мирослава", "Олеся", "Поліна", "Соломія", "Уляна", "Христина",
         "Яна", "Емілія", "Софія"}


def _extra_plan(i: int) -> dict:
    """Made-up teacher no. i: name, rates and weekly schedule. Deterministic — the same on every run."""
    rnd = random.Random(1000 + i)
    kids = rnd.sample(KIDS, rnd.randint(8, 16))
    titles, j = [], 0
    while j < len(kids):
        if j + 1 < len(kids) and rnd.random() < 0.2:
            titles.append(f"{kids[j]} та {kids[j + 1]}")
            j += 2
        else:
            titles.append(kids[j])
            j += 1
    busy, slots = set(), []
    for t in titles:
        for _ in range(rnd.choice((1, 1, 2))):
            for _try in range(20):
                wd = rnd.choices(range(7), weights=(5, 5, 5, 5, 5, 3, 1))[0]
                h = rnd.choice((9, 10, 11, 12) if wd >= 5 else (14, 15, 16, 17, 18, 19))
                if (wd, h) not in busy:
                    busy.add((wd, h))
                    slots.append((wd, h, rnd.choice((60, 60, 90)), t,
                                  f"Кабінет {rnd.randint(1, 8)}" if rnd.random() < 0.7 else ""))
                    break
    return {"name": f"{rnd.choice(EXTRA_FIRST)} {rnd.choice(EXTRA_LAST)}", "rate_ind": rnd.choice((220, 250, 280, 300)),
            "rate_grp": rnd.choice((140, 150, 160)), "slots": slots, "kids": kids, "rnd": rnd}


def _extra_events(i: int, today: date) -> list[dict]:
    start, end = sync_window(today)
    events, d = [], start
    slots = _extra_plan(i)["slots"]
    while d < end:
        for k, (wd, h, minutes, title, room) in enumerate(slots):
            if d.weekday() == wd:
                ev = {"id": f"t{i}-{d.isoformat()}-{k}", "summary": title, "_cal": f"demo-t{i}",
                      "start": {"dateTime": _iso(_utc(d, h, 0))},
                      "end": {"dateTime": _iso(_utc(d, h, 0) + timedelta(minutes=minutes))}}
                if room:
                    ev["location"] = room
                else:
                    ev["hangoutLink"] = MEET
                events.append(ev)
        d += timedelta(days=1)
    return events


def _add_extra_teacher(conn: sqlite3.Connection, i: int, today: date) -> None:
    plan = _extra_plan(i)
    email = f"teacher{i}.demo@gmail.com"
    conn.execute("INSERT INTO allowlist(email, role) VALUES (?, 'tutor')", (email,))
    conn.execute("INSERT INTO users(email, name, role, refresh_token, calendar_id, calendar_name, rate_ind, rate_grp) "
                 "VALUES (?, ?, 'tutor', 'demo', ?, 'Уроки', ?, ?)",
                 (email, plan["name"], f"demo-t{i}", plan["rate_ind"], plan["rate_grp"]))
    user = conn.execute("SELECT * FROM users WHERE email=?", (email,)).fetchone()
    subject = conn.execute("SELECT id FROM subjects ORDER BY id LIMIT 1 OFFSET ?", (i % 3,)).fetchone()
    if subject:
        conn.execute("INSERT INTO teacher_subjects(user_id, subject_id) VALUES (?,?)", (user["id"], subject["id"]))
    FAKE.event_list += _extra_events(i, today)
    sync_calendar(conn, user, FAKE, today)
    rnd = plan["rnd"]
    for kid in plan["kids"]:
        if rnd.random() < 0.9:          # every tenth has no full name yet, like in real life
            conn.execute("UPDATE children SET full_name=?, grade=? WHERE user_id=? AND name=?",
                         (f"{rnd.choice(KID_LAST)} {kid} {rnd.choice(KID_MID_F if kid in GIRLS else KID_MID_M)}", str(rnd.randint(5, 11)), user["id"], kid))
    _mark_past(conn, user["id"], today)


DEMO_CONTACTS = [
    {"who": "Мама", "name": "Олена", "phone": "050 000 00 02", "viber": "050 000 00 02", "telegram": "@demo_olena"},
    {"who": "Тато", "name": "Ігор", "phone": "067 000 00 03", "whatsapp": "067 000 00 03",
     "facebook": "https://www.facebook.com/profile.php?id=100000000000003"},
    {"who": "Учень", "telegram": "@demo_yaryna", "instagram": "@demo.yaryna"},
]


def _fill_children(conn: sqlite3.Connection, user_id: int) -> None:
    for name, (pib, grade) in PIB.items():
        conn.execute("UPDATE children SET full_name=?, grade=? WHERE user_id=? AND name=?",
                     (pib, grade, user_id, name))
    # fictional contacts: the child herself and both parents, with different messengers
    conn.execute("UPDATE children SET school='Ліцей №1', contacts=? WHERE user_id=? AND name='Ярина'",
                 (json.dumps(DEMO_CONTACTS, ensure_ascii=False), user_id))


def _mark_past(conn: sqlite3.Connection, user_id: int, today: date) -> None:
    """Past lessons are marked except the last two days; there are cancellations, late cancellations and absences."""
    now_utc = _iso(datetime.now(timezone.utc))
    cutoff = _iso(_utc(today - timedelta(days=2), 0, 0))
    past = conn.execute(
        "SELECT event_id, title, start_utc FROM events WHERE user_id=? AND start_utc<? ORDER BY start_utc",
        (user_id, now_utc),
    ).fetchall()
    children = {r["name"]: r["id"] for r in conn.execute("SELECT id, name FROM children WHERE user_id=?", (user_id,))}
    who = conn.execute("SELECT email FROM users WHERE id=?", (user_id,)).fetchone()["email"]   # author of the marks in the change log
    for i, e in enumerate(past):
        if e["start_utc"] >= cutoff:
            continue
        topic, hw, nxt = TOPICS[i % len(TOPICS)], HOMEWORK[i % len(HOMEWORK)], NEXT[i % len(NEXT)]
        if i % 11 == 5:
            save_mark(conn, user_id, e["event_id"], changed_by=who, status="cancelled",
                      cancelled_by=["student", "parents", "tutor"][i % 3], late=i % 2 == 1)
        elif "Орися" in e["title"] and i % 3 == 0:
            late = i % 2 == 0
            save_mark(conn, user_id, e["event_id"], changed_by=who, status="done", topic=topic, homework=hw, next_plan=nxt,
                      absent_child_ids=[children["Орися"]], late_child_ids=[children["Орися"]] if late else [])
        elif "Тарас" in e["title"] and i % 4 == 0:
            save_mark(conn, user_id, e["event_id"], changed_by=who, status="done", topic=topic, homework=hw,
                      absent_child_ids=[children["Тарас"]])
        else:
            save_mark(conn, user_id, e["event_id"], changed_by=who, status="done", topic=topic, homework=hw, next_plan=nxt,
                      note="Добре працював(ла) на уроці" if i % 4 == 0 else "")


def _ensure_sheet(conn: sqlite3.Connection, today: date) -> None:
    """An in-memory test «Облік уроків»: the previous month as the template, some students already there."""
    if FAKE.tabs:
        return
    prev = today.replace(day=1) - timedelta(days=1)
    people = [("Демченко Анна Петрівна", "8"), ("Петренко Ярина Олегівна", "9"), ("Шевченко Ірина Василівна", "11")]
    FAKE.create_spreadsheet(spreadsheet_body("Облік уроків", prev.year, prev.month, people, 250, 150))
    conn.execute("UPDATE users SET sheet_id=? WHERE email=?", (SHEET_ID, TUTOR_EMAIL))
    conn.execute("DELETE FROM sheet_cells")
