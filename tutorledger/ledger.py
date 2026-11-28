"""Предметна логіка: учні й групи, уроки, оплата, звіт за місяць."""
from __future__ import annotations

import calendar
import sqlite3
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone

from .config import KYIV
from .titles import is_trial, normalize, parse_title

MONTHS = [
    "Січень", "Лютий", "Березень", "Квітень", "Травень", "Червень",
    "Липень", "Серпень", "Вересень", "Жовтень", "Листопад", "Грудень",
]
MONTHS_GEN = [
    "січня", "лютого", "березня", "квітня", "травня", "червня",
    "липня", "серпня", "вересня", "жовтня", "листопада", "грудня",
]
WEEKDAYS = ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Нд"]
PALETTE = ["#4F7CAC", "#C0504D", "#9BBB59", "#8064A2", "#F79646", "#2C9C9C", "#B65C9E", "#7F7F3F"]

CANCELLED_BY = {"student": "учень", "parents": "батьки", "tutor": "я"}


# --- Учні та назви -------------------------------------------------------------

def ensure_title(conn: sqlite3.Connection, user_id: int, title: str) -> int:
    """Створює запис для нової назви події: розбирає дітей і години в дужках."""
    key = normalize(title)
    row = conn.execute(
        "SELECT id FROM titles WHERE user_id=? AND title_key=?", (user_id, key)
    ).fetchone()
    if row:
        return row["id"]
    count = conn.execute("SELECT COUNT(*) FROM titles WHERE user_id=?", (user_id,)).fetchone()[0]
    cur = conn.execute(
        "INSERT INTO titles(user_id, title_key, title, color) VALUES (?,?,?,?)",
        (user_id, key, title.strip(), PALETTE[count % len(PALETTE)]),
    )
    title_id = cur.lastrowid
    for pos, m in enumerate(parse_title(title)):
        child_id = find_or_create_child(conn, user_id, m.name)
        conn.execute(
            "INSERT OR IGNORE INTO title_members(title_id, child_id, hours, position) VALUES (?,?,?,?)",
            (title_id, child_id, m.hours, pos),
        )
    return title_id


def find_or_create_child(conn: sqlite3.Connection, user_id: int, name: str) -> int:
    key = normalize(name)
    for row in conn.execute("SELECT id, name FROM children WHERE user_id=?", (user_id,)):
        if normalize(row["name"]) == key:
            return row["id"]
    return conn.execute(
        "INSERT INTO children(user_id, name) VALUES (?,?)", (user_id, name.strip())
    ).lastrowid


def canonical_title_id(conn: sqlite3.Connection, title_id: int) -> int:
    seen = set()
    while title_id not in seen:
        seen.add(title_id)
        row = conn.execute("SELECT alias_of FROM titles WHERE id=?", (title_id,)).fetchone()
        if not row or not row["alias_of"]:
            return title_id
        title_id = row["alias_of"]
    return title_id


def merge_titles(conn: sqlite3.Connection, user_id: int, source_id: int, target_id: int) -> None:
    """«Аня 8 клас» → «Анна 8 клас»: події джерела рахуються як цільова назва."""
    target_id = canonical_title_id(conn, target_id)
    if source_id == target_id:
        return
    conn.execute("UPDATE titles SET alias_of=? WHERE user_id=? AND id=?", (target_id, user_id, source_id))
    conn.execute("UPDATE titles SET alias_of=? WHERE user_id=? AND alias_of=?", (target_id, user_id, source_id))
    # Діти, що лишилися лише в джерелі, і так самі, що й у цілі (за позицією) — переносимо.
    src = [r["child_id"] for r in conn.execute(
        "SELECT child_id FROM title_members WHERE title_id=? ORDER BY position", (source_id,))]
    dst = [r["child_id"] for r in conn.execute(
        "SELECT child_id FROM title_members WHERE title_id=? ORDER BY position", (target_id,))]
    if len(src) == len(dst):
        for s, d in zip(src, dst):
            if s != d:
                merge_children(conn, user_id, s, d)


def merge_children(conn: sqlite3.Connection, user_id: int, source_id: int, target_id: int) -> None:
    if source_id == target_id:
        return
    src = conn.execute("SELECT * FROM children WHERE id=? AND user_id=?", (source_id, user_id)).fetchone()
    dst = conn.execute("SELECT * FROM children WHERE id=? AND user_id=?", (target_id, user_id)).fetchone()
    if not src or not dst:
        return
    # ПІБ і клас не губимо: якщо в цілі порожньо, беремо з джерела.
    conn.execute(
        "UPDATE children SET full_name=?, grade=? WHERE id=?",
        (dst["full_name"] or src["full_name"], dst["grade"] or src["grade"], target_id),
    )
    for r in conn.execute("SELECT title_id, hours, position FROM title_members WHERE child_id=?", (source_id,)).fetchall():
        conn.execute(
            "INSERT OR IGNORE INTO title_members(title_id, child_id, hours, position) VALUES (?,?,?,?)",
            (r["title_id"], target_id, r["hours"], r["position"]),
        )
    conn.execute(
        "INSERT OR IGNORE INTO absences(user_id, event_id, child_id) "
        "SELECT user_id, event_id, ? FROM absences WHERE child_id=?",
        (target_id, source_id),
    )
    conn.execute("DELETE FROM children WHERE id=?", (source_id,))


def is_orphan(conn: sqlite3.Connection, child_id: int) -> bool:
    return conn.execute("SELECT 1 FROM title_members WHERE child_id=? LIMIT 1", (child_id,)).fetchone() is None


# --- Уроки ---------------------------------------------------------------------

@dataclass
class LessonMember:
    child_id: int
    name: str
    full_name: str
    grade: str
    hours: float
    absent: bool = False


@dataclass
class Lesson:
    event_id: str
    title: str
    title_id: int
    display_title: str
    color: str
    start: datetime  # Київ
    end: datetime
    status: str | None
    cancelled_by: str | None
    late: bool
    trial: bool
    topic: str
    note: str
    rate: float
    members: list[LessonMember] = field(default_factory=list)

    @property
    def is_group(self) -> bool:
        return len(self.members) > 1

    @property
    def kind(self) -> str:
        return "груп" if self.is_group else "інд"

    @property
    def duration_hours(self) -> float:
        return round((self.end - self.start).total_seconds() / 3600, 2)

    @property
    def display_hours(self) -> float:
        """Години, які рахуються: для інд. уроку — з дужок у назві, якщо вони там є."""
        if len(self.members) == 1:
            return self.members[0].hours
        return self.duration_hours

    @property
    def day(self) -> date:
        return self.start.date()

    def paid_members(self) -> list[LessonMember]:
        """Хто входить у ЗП: скасовані — ніхто, відсутні — ні."""
        if self.status == "cancelled":
            return []
        return [m for m in self.members if not (self.status == "done" and m.absent)]

    @property
    def planned(self) -> bool:
        return self.status is None

    @property
    def amount(self) -> float:
        return round(sum(m.hours * self.rate for m in self.paid_members()), 2)


def _parse_utc(value: str) -> datetime:
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def kyiv_range_utc(start: date, end_exclusive: date) -> tuple[str, str]:
    a = datetime.combine(start, time(0), KYIV).astimezone(timezone.utc)
    b = datetime.combine(end_exclusive, time(0), KYIV).astimezone(timezone.utc)
    return a.isoformat().replace("+00:00", "Z"), b.isoformat().replace("+00:00", "Z")


def month_bounds(year: int, month: int) -> tuple[date, date]:
    start = date(year, month, 1)
    end = date(year + (month == 12), month % 12 + 1, 1)
    return start, end


def add_months(year: int, month: int, delta: int) -> tuple[int, int]:
    idx = year * 12 + (month - 1) + delta
    return idx // 12, idx % 12 + 1


def last_day(year: int, month: int) -> int:
    return calendar.monthrange(year, month)[1]


def load_lessons(
    conn: sqlite3.Connection, user: sqlite3.Row, start: date, end_exclusive: date, include_hidden: bool = False
) -> list[Lesson]:
    a, b = kyiv_range_utc(start, end_exclusive)
    # Назви зіставляємо в Python, бо normalize() не виразити в SQL.
    titles = {r["title_key"]: r for r in conn.execute("SELECT * FROM titles WHERE user_id=?", (user["id"],))}
    by_id = {r["id"]: r for r in titles.values()}
    members_cache: dict[int, list[sqlite3.Row]] = {}

    def members_of(tid: int) -> list[sqlite3.Row]:
        if tid not in members_cache:
            members_cache[tid] = conn.execute(
                """SELECT c.id, c.name, c.full_name, c.grade, tm.hours
                   FROM title_members tm JOIN children c ON c.id=tm.child_id
                   WHERE tm.title_id=? ORDER BY tm.position, c.id""",
                (tid,),
            ).fetchall()
        return members_cache[tid]

    absences: dict[str, set[int]] = defaultdict(set)
    for r in conn.execute("SELECT event_id, child_id FROM absences WHERE user_id=?", (user["id"],)):
        absences[r["event_id"]].add(r["child_id"])

    lessons: list[Lesson] = []
    for e in conn.execute(
        """SELECT e.*, m.status, m.cancelled_by, m.late, m.trial, m.topic, m.note
           FROM events e LEFT JOIN marks m ON m.user_id=e.user_id AND m.event_id=e.event_id
           WHERE e.user_id=? AND e.removed=0 AND e.start_utc>=? AND e.start_utc<? ORDER BY e.start_utc""",
        (user["id"], a, b),
    ):
        t = titles.get(normalize(e["title"]))
        if t is None:
            continue
        canon = by_id.get(canonical_title_id(conn, t["id"]), t)
        if canon["hidden"] and not include_hidden:
            continue
        start_dt = _parse_utc(e["start_utc"]).astimezone(KYIV)
        end_dt = _parse_utc(e["end_utc"]).astimezone(KYIV)
        duration = round((end_dt - start_dt).total_seconds() / 3600, 2)
        mrows = members_of(canon["id"])
        # Години з дужок беремо з назви саме цієї події, якщо вони там є.
        own_hours = {normalize(m.name): m.hours for m in parse_title(e["title"]) if m.hours}
        members = [
            LessonMember(
                child_id=m["id"], name=m["name"], full_name=m["full_name"], grade=m["grade"],
                hours=float(own_hours.get(normalize(m["name"])) or m["hours"] or duration),
                absent=m["id"] in absences.get(e["event_id"], set()),
            )
            for m in mrows
        ]
        group = len(members) > 1
        rate = canon["price"] if canon["price"] is not None else (user["rate_grp"] if group else user["rate_ind"])
        lessons.append(
            Lesson(
                event_id=e["event_id"], title=e["title"], title_id=canon["id"],
                display_title=canon["title"], color=canon["color"] or PALETTE[0],
                start=start_dt, end=end_dt, status=e["status"], cancelled_by=e["cancelled_by"],
                late=bool(e["late"]), trial=bool(e["trial"]) or is_trial(e["title"]),
                topic=e["topic"] or "", note=e["note"] or "", rate=float(rate), members=members,
            )
        )
    return lessons


def save_mark(
    conn: sqlite3.Connection, user_id: int, event_id: str, *, status: str | None,
    cancelled_by: str | None = None, late: bool = False, trial: bool = False,
    topic: str = "", note: str = "", absent_child_ids: list[int] | None = None,
) -> None:
    if status not in (None, "done", "cancelled"):
        raise ValueError("status")
    if status != "cancelled":
        cancelled_by, late = None, False
    elif cancelled_by not in CANCELLED_BY:
        raise ValueError("Вкажіть, хто скасував урок")
    conn.execute(
        """INSERT INTO marks(user_id, event_id, status, cancelled_by, late, trial, topic, note, updated_at)
           VALUES (?,?,?,?,?,?,?,?,datetime('now'))
           ON CONFLICT(user_id, event_id) DO UPDATE SET status=excluded.status,
             cancelled_by=excluded.cancelled_by, late=excluded.late, trial=excluded.trial,
             topic=excluded.topic, note=excluded.note, updated_at=excluded.updated_at""",
        (user_id, event_id, status, cancelled_by, int(late), int(trial), topic.strip(), note.strip()),
    )
    if absent_child_ids is not None:
        conn.execute("DELETE FROM absences WHERE user_id=? AND event_id=?", (user_id, event_id))
        for cid in absent_child_ids:
            conn.execute(
                "INSERT OR IGNORE INTO absences(user_id, event_id, child_id) VALUES (?,?,?)",
                (user_id, event_id, cid),
            )


# --- Звіт за місяць ----------------------------------------------------------------

@dataclass
class ChildMonth:
    child_id: int
    name: str
    full_name: str
    grade: str
    done_dates: list[date] = field(default_factory=list)
    hours_ind: float = 0.0
    hours_grp: float = 0.0
    amount: float = 0.0
    planned_hours: float = 0.0
    planned_amount: float = 0.0


@dataclass
class MonthReport:
    year: int
    month: int
    children: list[ChildMonth]
    earned: float           # підтверджено (проведені)
    planned: float          # ще не позначені
    earned_first_half: float
    planned_first_half: float

    @property
    def total(self) -> float:
        return round(self.earned + self.planned, 2)


def month_report(lessons: list[Lesson], year: int, month: int) -> MonthReport:
    rows: dict[int, ChildMonth] = {}
    earned = planned = earned_h1 = planned_h1 = 0.0
    for lesson in lessons:
        if lesson.day.year != year or lesson.day.month != month:
            continue
        for m in lesson.paid_members():
            cm = rows.setdefault(m.child_id, ChildMonth(m.child_id, m.name, m.full_name, m.grade))
            money = round(m.hours * lesson.rate, 2)
            first_half = lesson.day.day <= 15
            if lesson.planned:
                cm.planned_hours += m.hours
                cm.planned_amount += money
                planned += money
                planned_h1 += money if first_half else 0
            else:
                if lesson.day not in cm.done_dates:
                    cm.done_dates.append(lesson.day)
                if lesson.is_group:
                    cm.hours_grp += m.hours
                else:
                    cm.hours_ind += m.hours
                cm.amount += money
                earned += money
                earned_h1 += money if first_half else 0
    children = sorted(rows.values(), key=lambda c: (c.full_name or c.name).casefold())
    return MonthReport(year, month, children, round(earned, 2), round(planned, 2), round(earned_h1, 2), round(planned_h1, 2))


def export_rows(lessons: list[Lesson], year: int, month: int) -> list[list]:
    """Дані для таблиці: [ПІБ, дата або «план», тип, години]."""
    out: list[list] = []
    plan: dict[tuple[str, str], float] = defaultdict(float)
    for lesson in lessons:
        if lesson.day.year != year or lesson.day.month != month or lesson.status == "cancelled":
            continue
        for m in lesson.members:
            pib = m.full_name or m.name
            plan[(pib, lesson.kind)] += m.hours
            if lesson.status == "done" and m.absent:
                continue
            kind = lesson.kind + ("-заплан" if lesson.planned else "")
            out.append([pib, lesson.day.strftime("%d.%m.%Y"), kind, m.hours])
    for (pib, kind), hours in sorted(plan.items()):
        out.append([pib, "план", kind, round(hours, 2)])
    return out


def fmt_hours(value: float) -> str:
    text = f"{value:.2f}".rstrip("0").rstrip(".")
    return text.replace(".", ",")


def fmt_money(value: float) -> str:
    whole = f"{value:,.2f}".replace(",", " ").replace(".", ",")
    return whole[:-3] if whole.endswith(",00") else whole


def week_start(d: date) -> date:
    return d - timedelta(days=d.weekday())
