"""Демо-режим для локальної перевірки без Google: тестові уроки й таблиця в пам'яті.

Вмикається лише командою `tutorledger demo` (слухає тільки 127.0.0.1, окрема база).
"""
from __future__ import annotations

import sqlite3
from datetime import date, datetime, time, timedelta, timezone

from .calendar_sync import sync_calendar, sync_window
from .config import KYIV
from .fake_google import FakeSheets
from .ledger import save_mark
from .template import spreadsheet_body

FAKE = FakeSheets()
SHEET_ID = "demo-sheet"
TUTOR_EMAIL = "teacher1.demo@gmail.com"
ADMIN_EMAIL = "admin.demo@gmail.com"

# день тижня (0 = пн) → (година, хвилини, тривалість у хв, назва події)
WEEKLY = {
    0: [(15, 30, 60, "Анна 8 клас"), (17, 0, 60, "Дарина та Влада")],
    1: [(16, 0, 60, "Ірина (1,5 год)"), (18, 0, 90, "Давід, Поліна та Богдан")],
    2: [(15, 30, 60, "Анна 8 клас"), (17, 0, 60, "Макар")],
    3: [(17, 0, 60, "Дарина та Влада"), (18, 0, 90, "Давід, Поліна та Богдан")],
    4: [(15, 0, 60, "Аня 8 клас"), (16, 30, 60, "Ірина (1,5 год)")],
    5: [(11, 0, 60, "Макар"), (12, 30, 60, "Пробне: Олег")],
    6: [],
}
PIB = {
    "Анна 8 клас": ("Демченко Анна Петрівна", "8"),
    "Дарина": ("Петренко Дарина Олегівна", "9"),
    "Влада": ("Коваль Влада Ігорівна", "9"),
    "Ірина": ("Шевченко Ірина Василівна", "11"),
    "Давід": ("Захарченко Давід Андрійович", "7"),
    "Поліна": ("Білоус Поліна Сергіївна", "7"),
    "Олег": ("Бондар Олег Миколайович", "6"),
    # «Богдан», «Макар» і «Аня 8 клас» без ПІБ — щоб було видно попередження
}
TOPICS = ["Дроби", "Рівняння", "Відсотки", "Подібність трикутників", "Квадратні рівняння",
          "Площі фігур", "Степені", "Системи рівнянь", "Функції", "Підготовка до НМТ"]


def _utc(d: date, h: int, m: int) -> datetime:
    return datetime.combine(d, time(h, m), KYIV).astimezone(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def build_events(today: date) -> list[dict]:
    start, end = sync_window(today)
    events = []
    d = start
    while d < end:
        for h, m, minutes, title in WEEKLY[d.weekday()]:
            s = _utc(d, h, m)
            events.append({
                "id": f"demo-{d.isoformat()}-{h:02d}{m:02d}",
                "summary": title,
                "start": {"dateTime": _iso(s)},
                "end": {"dateTime": _iso(s + timedelta(minutes=minutes))},
            })
        d += timedelta(days=1)
    # Кілька уроків сьогодні від поточного часу — щоб працювала картка «Сьогодні першим».
    now = datetime.now(KYIV)
    for i, title in enumerate(["Анна 8 клас", "Дарина та Влада"]):
        s = (now + timedelta(hours=1 + i * 2)).replace(minute=0, second=0, microsecond=0)
        if s.date() == today:
            events.append({
                "id": f"demo-today-{i}", "summary": title,
                "start": {"dateTime": _iso(s.astimezone(timezone.utc))},
                "end": {"dateTime": _iso((s + timedelta(hours=1)).astimezone(timezone.utc))},
            })
    return events


def seed(conn: sqlite3.Connection, today: date) -> None:
    FAKE.calendars_list = [
        {"id": "primary", "summary": TUTOR_EMAIL, "primary": True, "backgroundColor": "#9e69af"},
        {"id": "cal1", "summary": "Пані Людмила - вчитель математики", "backgroundColor": "#4f7cac"},
    ]
    if conn.execute("SELECT 1 FROM users LIMIT 1").fetchone():
        FAKE.event_list = build_events(today)
        _ensure_sheet(conn, today)
        return
    conn.execute("INSERT INTO allowlist(email, role) VALUES (?, 'tutor')", (TUTOR_EMAIL,))
    conn.execute("INSERT INTO allowlist(email, role) VALUES (?, 'admin')", (ADMIN_EMAIL,))
    conn.execute(
        "INSERT INTO users(email, name, role, refresh_token, calendar_id, calendar_name) "
        "VALUES (?, 'Вчитель (демо)', 'tutor', 'demo', 'cal1', 'Пані Людмила - вчитель математики')",
        (TUTOR_EMAIL,),
    )
    conn.execute(
        "INSERT INTO users(email, name, role, refresh_token) VALUES (?, 'Адміністратор (демо)', 'admin', 'demo')",
        (ADMIN_EMAIL,),
    )
    FAKE.event_list = build_events(today)
    tutor = conn.execute("SELECT * FROM users WHERE email=?", (TUTOR_EMAIL,)).fetchone()
    sync_calendar(conn, tutor, FAKE, today)

    for name, (pib, grade) in PIB.items():
        conn.execute("UPDATE children SET full_name=?, grade=? WHERE user_id=? AND name=?",
                     (pib, grade, tutor["id"], name))
    vlada = conn.execute("SELECT id FROM children WHERE name='Влада'").fetchone()["id"]

    # Минулі уроки позначені, крім останніх двох днів; один скасовано, Влада раз відсутня.
    now_utc = _iso(datetime.now(timezone.utc))
    cutoff = _iso(_utc(today - timedelta(days=2), 0, 0))
    past = conn.execute(
        "SELECT event_id, title, start_utc FROM events WHERE user_id=? AND start_utc<? ORDER BY start_utc",
        (tutor["id"], now_utc),
    ).fetchall()
    for i, e in enumerate(past):
        if e["start_utc"] >= cutoff:
            continue
        topic = TOPICS[i % len(TOPICS)]
        if i % 11 == 5:
            save_mark(conn, tutor["id"], e["event_id"], status="cancelled",
                      cancelled_by=["student", "parents", "tutor"][i % 3], late=i % 2 == 0)
        elif "Влада" in e["title"] and i % 3 == 0:
            save_mark(conn, tutor["id"], e["event_id"], status="done", topic=topic, absent_child_ids=[vlada])
        else:
            save_mark(conn, tutor["id"], e["event_id"], status="done", topic=topic,
                      note="Добре працював(ла) на уроці" if i % 4 == 0 else "")
    _ensure_sheet(conn, today)


def _ensure_sheet(conn: sqlite3.Connection, today: date) -> None:
    """Тестова «Облік уроків» у пам'яті: попередній місяць як шаблон, частина учнів уже є."""
    if FAKE.tabs:
        return
    prev = today.replace(day=1) - timedelta(days=1)
    people = [("Демченко Анна Петрівна", "8"), ("Петренко Дарина Олегівна", "9"), ("Шевченко Ірина Василівна", "11")]
    FAKE.create_spreadsheet(spreadsheet_body("Облік уроків", prev.year, prev.month, people, 250, 150))
    conn.execute("UPDATE users SET sheet_id=? WHERE email=?", (SHEET_ID, TUTOR_EMAIL))
    conn.execute("DELETE FROM sheet_cells")
