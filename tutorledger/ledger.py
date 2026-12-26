"""Domain logic: students and groups, lessons, pay, the month report."""
from __future__ import annotations

import calendar
import sqlite3
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from typing import NamedTuple

from . import rates as rates_mod
from .config import KYIV
from .titles import format_from, grade_from, is_trial, normalize, parse_title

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


# --- Students and titles -----------------------------------------------------------

def ensure_title(conn: sqlite3.Connection, user_id: int, title: str) -> int:
    """Creates the record for a new event title: parses the children and the hours in brackets."""
    key = normalize(title)
    row = conn.execute(
        "SELECT id FROM titles WHERE user_id=? AND title_key=?", (user_id, key)
    ).fetchone()
    if row:
        return row["id"]
    count = conn.execute("SELECT COUNT(*) FROM titles WHERE user_id=?", (user_id,)).fetchone()[0]
    cur = conn.execute(
        "INSERT INTO titles(user_id, title_key, title, color, format) VALUES (?,?,?,?,?)",
        (user_id, key, title.strip(), PALETTE[count % len(PALETTE)], format_from(title)),
    )
    title_id = cur.lastrowid
    trial = is_trial(title)
    for pos, m in enumerate(parse_title(title)):
        child_id = find_or_create_child(conn, user_id, m.name, status="trial" if trial else "regular")
        conn.execute(
            "INSERT OR IGNORE INTO title_members(title_id, child_id, hours, position) VALUES (?,?,?,?)",
            (title_id, child_id, m.hours, pos),
        )
    return title_id


def find_or_create_child(conn: sqlite3.Connection, user_id: int, name: str, status: str = "regular") -> int:
    key = normalize(name)
    for row in conn.execute("SELECT id, name FROM children WHERE user_id=?", (user_id,)):
        if normalize(row["name"]) == key:
            return row["id"]
    return conn.execute(
        "INSERT INTO children(user_id, name, status, grade) VALUES (?,?,?,?)",
        (user_id, name.strip(), status, grade_from(name)),
    ).lastrowid


def tidy_children(conn: sqlite3.Connection, user_id: int) -> None:
    """Strips «(онлайн)» from names, merges the duplicates this creates, and takes the grade from the name."""
    rows = conn.execute("SELECT id, name, grade FROM children WHERE user_id=? ORDER BY id", (user_id,)).fetchall()
    by_key: dict[str, int] = {}
    for r in rows:
        clean = parse_title(r["name"])[0].name if "(" in r["name"] else r["name"]
        key = normalize(clean)
        if key in by_key and by_key[key] != r["id"]:
            merge_children(conn, user_id, r["id"], by_key[key])
            continue
        by_key[key] = r["id"]
        if clean != r["name"]:
            conn.execute("UPDATE children SET name=? WHERE id=?", (clean, r["id"]))
        if not r["grade"] and grade_from(clean):
            conn.execute("UPDATE children SET grade=? WHERE id=?", (grade_from(clean), r["id"]))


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
    """«Аня 8 клас» → «Анна 8 клас»: the source title's events count as the target title."""
    target_id = canonical_title_id(conn, target_id)
    if source_id == target_id:
        return
    conn.execute("UPDATE titles SET alias_of=? WHERE user_id=? AND id=?", (target_id, user_id, source_id))
    conn.execute("UPDATE titles SET alias_of=? WHERE user_id=? AND alias_of=?", (target_id, user_id, source_id))
    # Children left only in the source are the same as in the target (by position) — move them over.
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
    from . import contacts, school

    # Do not lose the full name, grade and contacts: if the target has none, take them from the source.
    both = contacts.union(contacts.load(dst["contacts"]), contacts.load(src["contacts"]))
    student_id = dst["student_id"] or src["student_id"]
    conn.execute(
        "UPDATE children SET full_name=?, grade=?, student_id=?, contacts=? WHERE id=?",
        (dst["full_name"] or src["full_name"], dst["grade"] or src["grade"], student_id, contacts.dumps(both),
         target_id),
    )
    if student_id and both:
        school.add_contacts(conn, student_id, both)
    for r in conn.execute("SELECT title_id, hours, position FROM title_members WHERE child_id=?", (source_id,)).fetchall():
        conn.execute(
            "INSERT OR IGNORE INTO title_members(title_id, child_id, hours, position) VALUES (?,?,?,?)",
            (r["title_id"], target_id, r["hours"], r["position"]),
        )
    conn.execute(
        "INSERT OR IGNORE INTO absences(user_id, event_id, child_id, late) "
        "SELECT user_id, event_id, ?, late FROM absences WHERE child_id=?",
        (target_id, source_id),
    )
    conn.execute(
        "INSERT OR IGNORE INTO child_reports(user_id, event_id, child_id, report) "
        "SELECT user_id, event_id, ?, report FROM child_reports WHERE child_id=?",
        (target_id, source_id),
    )
    conn.execute("UPDATE parent_payments SET child_id=? WHERE child_id=?", (target_id, source_id))
    conn.execute("DELETE FROM children WHERE id=?", (source_id,))


def is_orphan(conn: sqlite3.Connection, child_id: int) -> bool:
    """In no title and without payments — nothing is lost when the child is deleted."""
    return conn.execute("SELECT 1 FROM title_members WHERE child_id=? UNION ALL "
                        "SELECT 1 FROM parent_payments WHERE child_id=? LIMIT 1", (child_id, child_id)).fetchone() is None


# --- Subjects -------------------------------------------------------------------------

def teacher_subjects(conn: sqlite3.Connection, user_id: int) -> list[sqlite3.Row]:
    """The teacher's subjects, main one first."""
    return conn.execute(
        """SELECT s.id, s.name FROM teacher_subjects ts JOIN subjects s ON s.id=ts.subject_id
           WHERE ts.user_id=? ORDER BY ts.position, s.name COLLATE NOCASE""", (user_id,)).fetchall()


def subject_exists(conn: sqlite3.Connection, subject_id: int | None) -> bool:
    return subject_id is not None and conn.execute(
        "SELECT 1 FROM subjects WHERE id=?", (subject_id,)).fetchone() is not None


# --- Lessons -------------------------------------------------------------------------

KEEP = object()   # save_mark: leave this field as it is

# A late cancellation by the family is paid in full; one by the teacher is not.
PAID_LATE_BY = ("student", "parents")
FORMATS = {"online": "Онлайн", "offline": "Очно"}


@dataclass
class LessonMember:
    child_id: int
    name: str
    full_name: str
    grade: str
    hours: float
    absent: bool = False
    absent_late: bool = False   # cancelled their own participation late — paid
    status: str = "regular"     # regular | trial | declined
    report: str = ""            # the teacher's report about this child in a group lesson


@dataclass
class Lesson:
    event_id: str
    title: str
    title_id: int
    display_title: str
    color: str
    start: datetime  # Kyiv
    end: datetime
    status: str | None
    cancelled_by: str | None
    late: bool
    trial: bool
    topic: str
    note: str
    rate: float                 # teacher pay per hour per child
    members: list[LessonMember] = field(default_factory=list)
    homework: str = ""
    next_plan: str = ""
    format: str | None = None   # online | offline | None (unknown)
    format_override: str | None = None
    meet_url: str = ""
    board_url: str = ""
    location: str = ""
    share: float = 0.5          # the school's share of the parent price
    prev: "Lesson | None" = None
    changed_by: str = ""        # email of whoever last changed the mark
    subject_id: int | None = None   # mark > title > the teacher's main subject
    subject: str = ""
    subject_override: int | None = None   # set on this lesson in the mark form
    title_subject: str = ""         # what the lesson would be without the override
    multi_subject: bool = False     # the teacher has several subjects — worth showing which one
    source: str = "calendar"        # calendar | manual | moved (lessons.py)
    series: str = ""                # manual weekly lessons added together
    origin: str = ""                # moved: the teacher it was handed over from

    @property
    def is_group(self) -> bool:
        return len(self.members) > 1

    @property
    def alone(self) -> bool:
        """A group lesson only one child came to, with nobody else paid (no late cancellations among the absent):
        it is an individual lesson for that child — individual rate and parent price, the «Індив» column
        (owner, 2026-12-14). Nobody present at all is not «alone»."""
        if len(self.members) < 2 or self.status != "done":
            return False
        present = [m for m in self.members if not m.absent]
        return len(present) == 1 and len(self.paid_members()) == 1

    @property
    def paid_as_group(self) -> bool:
        """How the lesson is paid and written to the sheet; `is_group` stays what was scheduled."""
        return self.is_group and not self.alone

    @property
    def kind(self) -> str:
        return "груп" if self.paid_as_group else "інд"

    @property
    def duration_hours(self) -> float:
        return round((self.end - self.start).total_seconds() / 3600, 2)

    @property
    def display_hours(self) -> float:
        """Hours that count: for an individual lesson — from brackets in the title, if present."""
        if len(self.members) == 1:
            return self.members[0].hours
        return self.duration_hours

    @property
    def day(self) -> date:
        return self.start.date()

    @property
    def late_paid(self) -> bool:
        """A late cancellation by the student or parents — paid in full."""
        return self.status == "cancelled" and self.late and self.cancelled_by in PAID_LATE_BY

    @property
    def confirmed(self) -> bool:
        """The lesson is marked and counts towards pay as confirmed (done or cancelled late by the family)."""
        return self.status == "done" or self.late_paid

    def paid_members(self) -> list[LessonMember]:
        """Who is included in pay. Cancelled — nobody (except a late cancellation by the family), absent — no,
        but a child who cancelled their part of a group lesson late is paid."""
        if self.status == "cancelled":
            return list(self.members) if self.late_paid else []
        if self.status == "done":
            return [m for m in self.members if not m.absent or m.absent_late]
        return list(self.members)

    @property
    def reports(self) -> list[LessonMember]:
        """Children the teacher wrote a report about (group lessons)."""
        return [m for m in self.members if m.report]

    @property
    def planned(self) -> bool:
        return self.status is None

    @property
    def parent_rate(self) -> float:
        """Parent price per hour per child, rounded to whole hryvnias."""
        return float(round(self.rate / (1 - self.share))) if self.share < 1 else self.rate

    @property
    def amount(self) -> float:
        return round(sum(m.hours * self.rate for m in self.paid_members()), 2)

    @property
    def parent_amount(self) -> float:
        return round(sum(m.hours * self.parent_rate for m in self.paid_members()), 2)

    @property
    def school_amount(self) -> float:
        return round(self.parent_amount - self.amount, 2)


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


def _is_url(text: str) -> bool:
    return text.strip().lower().startswith(("http://", "https://"))


def load_lessons(
    conn: sqlite3.Connection, user: sqlite3.Row, start: date, end_exclusive: date, include_hidden: bool = False
) -> list[Lesson]:
    a, b = kyiv_range_utc(start, end_exclusive)
    # Titles are matched in Python because normalize() cannot be expressed in SQL.
    titles = {r["title_key"]: r for r in conn.execute("SELECT * FROM titles WHERE user_id=?", (user["id"],))}
    by_id = {r["id"]: r for r in titles.values()}
    members_cache: dict[int, list[sqlite3.Row]] = {}

    def members_of(tid: int) -> list[sqlite3.Row]:
        if tid not in members_cache:
            members_cache[tid] = conn.execute(
                """SELECT c.id, c.name, c.full_name, c.grade, c.status, tm.hours
                   FROM title_members tm JOIN children c ON c.id=tm.child_id
                   WHERE tm.title_id=? ORDER BY tm.position, c.id""",
                (tid,),
            ).fetchall()
        return members_cache[tid]

    absences: dict[str, dict[int, bool]] = defaultdict(dict)
    for r in conn.execute("SELECT event_id, child_id, late FROM absences WHERE user_id=?", (user["id"],)):
        absences[r["event_id"]][r["child_id"]] = bool(r["late"])
    reports: dict[str, dict[int, str]] = defaultdict(dict)
    for r in conn.execute("SELECT event_id, child_id, report FROM child_reports WHERE user_id=?", (user["id"],)):
        reports[r["event_id"]][r["child_id"]] = r["report"]

    mine = teacher_subjects(conn, user["id"])
    main_subject = mine[0]["id"] if mine else None
    subject_names = {r["id"]: r["name"] for r in conn.execute("SELECT id, name FROM subjects")}

    # Rates by month (rates.py): each lesson is paid at the rates of its own month.
    rate_tl = rates_mod.timeline(conn, user["id"])
    month_rates: dict[tuple[int, int], rates_mod.Rates] = {}
    teacher_names: dict[int, str] = {}
    lessons: list[Lesson] = []
    # Everything that depends only on the title text is computed once per title: a weekly lesson repeats dozens of times.
    per_title: dict[str, tuple] = {}
    name_key: dict[int, str] = {}
    for e in conn.execute(
        """SELECT e.*, m.status, m.cancelled_by, m.late, m.trial, m.topic, m.note,
                  m.homework, m.next_plan, m.format AS mark_format, m.changed_by, m.subject_id AS mark_subject
           FROM events e LEFT JOIN marks m ON m.user_id=e.user_id AND m.event_id=e.event_id
           WHERE e.user_id=? AND e.removed=0 AND e.start_utc>=? AND e.start_utc<? ORDER BY e.start_utc""",
        (user["id"], a, b),
    ):
        info = per_title.get(e["title"])
        if info is None:
            t = titles.get(normalize(e["title"]))
            canon = by_id.get(canonical_title_id(conn, t["id"]), t) if t is not None else None
            # Hours in brackets are taken from this particular event's title, if present.
            own = {normalize(m.name): m.hours for m in parse_title(e["title"]) if m.hours} if t is not None else {}
            info = per_title[e["title"]] = (canon, own, is_trial(e["title"]))
        canon, own_hours, title_trial = info
        if canon is None:
            continue
        if canon["hidden"] and not include_hidden:
            continue
        start_dt = _parse_utc(e["start_utc"]).astimezone(KYIV)
        end_dt = _parse_utc(e["end_utc"]).astimezone(KYIV)
        duration = round((end_dt - start_dt).total_seconds() / 3600, 2)
        mrows = members_of(canon["id"])
        for m in mrows:
            if m["id"] not in name_key:
                name_key[m["id"]] = normalize(m["name"])
        ev_abs = absences.get(e["event_id"], {})
        ev_rep = reports.get(e["event_id"], {})
        group = len(mrows) > 1
        members = []
        for m in mrows:
            hours = float(own_hours.get(name_key[m["id"]]) or m["hours"] or duration)
            if group:
                # nobody spends longer in a group lesson than the lesson itself lasts
                hours = min(hours, duration)
            members.append(LessonMember(
                child_id=m["id"], name=m["name"], full_name=m["full_name"], grade=m["grade"], hours=hours,
                absent=m["id"] in ev_abs, absent_late=ev_abs.get(m["id"], False), status=m["status"],
                report=ev_rep.get(m["id"], ""),
            ))
        ym = (start_dt.year, start_dt.month)
        if ym not in month_rates:
            month_rates[ym] = rates_mod.pick(rate_tl, user, *ym)
        mr = month_rates[ym]
        share = mr.share_pct / 100
        rate = canon["price"] if canon["price"] is not None else (mr.grp if group else mr.ind)
        meet = e["meet_url"] or canon["meet_url"]
        board = e["board_url"] or canon["board_url"]
        location = e["location"] or ""
        title_subject_id = next((sid for sid in (canon["subject_id"], main_subject) if sid in subject_names), None)
        subject_id = e["mark_subject"] if e["mark_subject"] in subject_names else title_subject_id
        fmt = e["mark_format"] or canon["format"] or (
            "online" if e["meet_url"] else ("offline" if location and not _is_url(location) else None)
        )
        lessons.append(
            Lesson(
                event_id=e["event_id"], title=e["title"], title_id=canon["id"],
                display_title=canon["title"], color=canon["color"] or PALETTE[0],
                start=start_dt, end=end_dt, status=e["status"], cancelled_by=e["cancelled_by"],
                late=bool(e["late"]), trial=bool(e["trial"]) or title_trial,
                topic=e["topic"] or "", note=e["note"] or "", rate=float(rate), members=members,
                homework=e["homework"] or "", next_plan=e["next_plan"] or "",
                format=fmt or None, format_override=e["mark_format"], meet_url=meet, board_url=board,
                location=location if not _is_url(location) else "", share=share,
                changed_by=e["changed_by"] or "",
                subject_id=subject_id, subject=subject_names.get(subject_id, ""),
                title_subject=subject_names.get(title_subject_id, ""),
                subject_override=e["mark_subject"] if e["mark_subject"] in subject_names else None,
                multi_subject=len(mine) > 1,
                source=e["source"], series=e["series"] or "", origin=_teacher_name(conn, teacher_names, e["origin_user"]),
            )
        )
        if canon["price"] is None and lessons[-1].alone:
            lessons[-1].rate = float(mr.ind)   # one child came to a group lesson: paid as individual
    return lessons


def _teacher_name(conn: sqlite3.Connection, cache: dict[int, str], uid: int | None) -> str:
    if not uid:
        return ""
    if uid not in cache:
        r = conn.execute("SELECT name, email FROM users WHERE id=?", (uid,)).fetchone()
        cache[uid] = (r["name"] or r["email"]) if r else ""
    return cache[uid]


def attach_previous(conn: sqlite3.Connection, user: sqlite3.Row, lessons: list[Lesson], days: int = 180) -> None:
    """For the "before the lesson" card: the previous done lesson with the same title (student or group)."""
    if not lessons:
        return
    first = min(lesson.day for lesson in lessons)
    last = max(lesson.day for lesson in lessons)
    history = load_lessons(conn, user, first - timedelta(days=days), last + timedelta(days=1), include_hidden=True)
    done: dict[int, list[Lesson]] = defaultdict(list)
    for h in history:
        if h.status == "done":
            done[h.title_id].append(h)
    for lesson in lessons:
        before = [h for h in done.get(lesson.title_id, []) if h.start < lesson.start]
        lesson.prev = before[-1] if before else None


def save_mark(
    conn: sqlite3.Connection, user_id: int, event_id: str, *, status: str | None,
    cancelled_by: str | None = None, late: bool = False, trial: bool = False,
    topic: str = "", note: str = "", homework: str = "", next_plan: str = "", format: str | None = None,
    absent_child_ids: list[int] | None = None, late_child_ids: list[int] | None = None,
    child_reports: dict[int, str] | None = None, changed_by: str | None = None,
    subject_id: int | None | object = KEEP,
) -> None:
    """child_reports: {child_id: text} for a group lesson; None leaves the saved reports as they are.
    subject_id: this lesson's subject (None — the title's); KEEP leaves it as it is (quick marks do not send it)."""
    if status not in (None, "done", "cancelled"):
        raise ValueError("status")
    if format not in (None, "online", "offline"):
        raise ValueError("format")
    if status != "cancelled":
        cancelled_by, late = None, False
    elif cancelled_by not in CANCELLED_BY:
        raise ValueError("Вкажіть, хто скасував урок")
    before = conn.execute("SELECT * FROM marks WHERE user_id=? AND event_id=?", (user_id, event_id)).fetchone()
    if subject_id is KEEP:
        subject_id = before["subject_id"] if before else None
    elif subject_id is not None and not subject_exists(conn, subject_id):
        raise ValueError("Такого предмета немає")
    absent_before = {(r["child_id"], r["late"]) for r in conn.execute(
        "SELECT child_id, late FROM absences WHERE user_id=? AND event_id=?", (user_id, event_id))}
    conn.execute(
        """INSERT INTO marks(user_id, event_id, status, cancelled_by, late, trial, topic, note,
                             homework, next_plan, format, changed_by, subject_id, updated_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,datetime('now'))
           ON CONFLICT(user_id, event_id) DO UPDATE SET status=excluded.status,
             cancelled_by=excluded.cancelled_by, late=excluded.late, trial=excluded.trial,
             topic=excluded.topic, note=excluded.note, homework=excluded.homework,
             next_plan=excluded.next_plan, format=excluded.format, changed_by=excluded.changed_by,
             subject_id=excluded.subject_id, updated_at=excluded.updated_at""",
        (user_id, event_id, status, cancelled_by, int(late), int(trial), topic.strip(), note.strip(),
         homework.strip(), next_plan.strip(), format, changed_by, subject_id),
    )
    if absent_child_ids is not None:
        late_set = set(late_child_ids or [])
        conn.execute("DELETE FROM absences WHERE user_id=? AND event_id=?", (user_id, event_id))
        for cid in absent_child_ids:
            conn.execute(
                "INSERT OR IGNORE INTO absences(user_id, event_id, child_id, late) VALUES (?,?,?,?)",
                (user_id, event_id, cid, int(cid in late_set)),
            )
    # change log: what exactly differs from the previous mark
    what = []
    prev = dict(before) if before else {}
    new_vals = {"status": status, "cancelled_by": cancelled_by, "late": int(late), "trial": int(trial),
                "topic": topic.strip(), "homework": homework.strip(), "next_plan": next_plan.strip(),
                "note": note.strip(), "format": format, "subject_id": subject_id}
    labels = [("status", "статус"), ("cancelled_by", "хто скасував"), ("late", "пізнє скасування"), ("trial", "пробний"),
              ("topic", "тема"), ("homework", "ДЗ"), ("next_plan", "план"), ("note", "нотатка"), ("format", "формат"),
              ("subject_id", "предмет")]
    for key, label in labels:
        old_v = prev.get(key, None if key in ("status", "cancelled_by", "format", "subject_id")
                         else (0 if key in ("late", "trial") else ""))
        if (old_v or None) != (new_vals[key] or None):
            what.append(label)
    if absent_child_ids is not None:
        absent_now = {(cid, int(cid in set(late_child_ids or []))) for cid in absent_child_ids}
        if absent_now != absent_before:
            what.append("присутність")
    if child_reports is not None and _save_child_reports(conn, user_id, event_id, child_reports):
        what.append("звіти")
    if what:
        conn.execute("INSERT INTO mark_log(user_id, event_id, status, cancelled_by, late, what, changed_by) VALUES (?,?,?,?,?,?,?)",
                     (user_id, event_id, status, cancelled_by, int(late), ", ".join(what), changed_by))


def _save_child_reports(conn: sqlite3.Connection, user_id: int, event_id: str, reports: dict[int, str]) -> bool:
    """Writes the given children's reports (an empty text removes one). Returns True if anything changed."""
    own = {r["id"] for r in conn.execute("SELECT id FROM children WHERE user_id=?", (user_id,))}
    before = {r["child_id"]: r["report"] for r in conn.execute(
        "SELECT child_id, report FROM child_reports WHERE user_id=? AND event_id=?", (user_id, event_id))}
    changed = False
    for cid, text in reports.items():
        text = text.strip()
        if cid not in own or before.get(cid, "") == text:
            continue
        changed = True
        if text:
            conn.execute(
                "INSERT INTO child_reports(user_id, event_id, child_id, report) VALUES (?,?,?,?) "
                "ON CONFLICT(user_id, event_id, child_id) DO UPDATE SET report=excluded.report",
                (user_id, event_id, cid, text))
        else:
            conn.execute("DELETE FROM child_reports WHERE user_id=? AND event_id=? AND child_id=?",
                         (user_id, event_id, cid))
    return changed


# --- Month report ----------------------------------------------------------------------

@dataclass
class MonthPart:
    """Where the child studied: individually or in a particular group."""
    title_id: int
    group: str                 # '' — individual; otherwise the group title
    dates: list[date] = field(default_factory=list)
    late_dates: list[date] = field(default_factory=list)
    hours: float = 0.0
    amount: float = 0.0
    planned_hours: float = 0.0
    trial: bool = False
    from_group: str = ""       # individual because only this child came to the group lesson (Lesson.alone)

    @property
    def label(self) -> str:
        base = (f"група «{self.group}»" if self.group
                else f"інд. (з групи «{self.from_group}»)" if self.from_group else "інд.")
        return base + (", пробне" if self.trial else "")


@dataclass
class ChildMonth:
    child_id: int
    name: str
    full_name: str
    grade: str
    done_dates: list[date] = field(default_factory=list)
    late_dates: list[date] = field(default_factory=list)   # late cancellations that are paid
    hours_ind: float = 0.0
    hours_grp: float = 0.0
    amount: float = 0.0
    planned_hours: float = 0.0
    planned_amount: float = 0.0
    revenue: float = 0.0            # what the parents pay for confirmed lessons
    revenue_planned: float = 0.0
    parts: dict[tuple[int, bool], MonthPart] = field(default_factory=dict)   # (title_id, paid as group) → part

    def sorted_parts(self) -> list[MonthPart]:
        return sorted(self.parts.values(), key=lambda p: (bool(p.group), p.group.casefold()))


@dataclass
class MonthReport:
    year: int
    month: int
    children: list[ChildMonth]
    earned: float           # teacher pay: confirmed (done + late cancellations by the family)
    planned: float          # teacher pay: not marked yet
    earned_first_half: float
    planned_first_half: float
    revenue: float = 0.0          # parent price for confirmed lessons
    revenue_planned: float = 0.0
    school: float = 0.0           # the school's share of confirmed lessons

    @property
    def total(self) -> float:
        return round(self.earned + self.planned, 2)


def month_report(lessons: list[Lesson], year: int, month: int) -> MonthReport:
    rows: dict[int, ChildMonth] = {}
    earned = planned = earned_h1 = planned_h1 = revenue = revenue_planned = 0.0
    for lesson in lessons:
        if lesson.day.year != year or lesson.day.month != month:
            continue
        first_half = lesson.day.day <= 15
        for m in lesson.paid_members():
            cm = rows.setdefault(m.child_id, ChildMonth(m.child_id, m.name, m.full_name, m.grade))
            part = cm.parts.setdefault(
                (lesson.title_id, lesson.paid_as_group),
                MonthPart(lesson.title_id, lesson.display_title if lesson.paid_as_group else "", trial=lesson.trial,
                          from_group=lesson.display_title if lesson.alone else ""))
            money = round(m.hours * lesson.rate, 2)
            parent = round(m.hours * lesson.parent_rate, 2)
            if lesson.planned:
                part.planned_hours += m.hours
                cm.planned_hours += m.hours
                cm.planned_amount += money
                cm.revenue_planned += parent
                planned += money
                revenue_planned += parent
                planned_h1 += money if first_half else 0
                continue
            late = lesson.late_paid or (m.absent and m.absent_late)
            for dates in ((cm.late_dates, part.late_dates) if late else (cm.done_dates, part.dates)):
                if lesson.day not in dates:
                    dates.append(lesson.day)
            part.hours += m.hours
            part.amount += money
            if lesson.paid_as_group:
                cm.hours_grp += m.hours
            else:
                cm.hours_ind += m.hours
            cm.amount += money
            cm.revenue += parent
            earned += money
            revenue += parent
            earned_h1 += money if first_half else 0
    children = sorted(rows.values(), key=lambda c: (c.full_name or c.name).casefold())
    return MonthReport(
        year, month, children, round(earned, 2), round(planned, 2), round(earned_h1, 2), round(planned_h1, 2),
        revenue=round(revenue, 2), revenue_planned=round(revenue_planned, 2), school=round(revenue - earned, 2),
    )


def export_rows(lessons: list[Lesson], year: int, month: int) -> list[list]:
    """Rows for export: [full name, date or «план», type, hours]."""
    out: list[list] = []
    plan: dict[tuple[str, str], float] = defaultdict(float)
    for lesson in lessons:
        if lesson.day.year != year or lesson.day.month != month:
            continue
        if lesson.status == "cancelled" and not lesson.late_paid:
            continue
        paid = {m.child_id for m in lesson.paid_members()}
        for m in lesson.members:
            pib = m.full_name or m.name
            plan[(pib, "груп" if lesson.is_group else "інд")] += m.hours   # the plan is what was scheduled
            if m.child_id not in paid:
                continue
            kind = lesson.kind + ("-заплан" if lesson.planned else "")
            out.append([pib, lesson.day.strftime("%d.%m.%Y"), kind, m.hours])
    for (pib, kind), hours in sorted(plan.items()):
        out.append([pib, "план", kind, round(hours, 2)])
    return out


WINDOW_MIN = 30   # a gap this long between two lessons of one day shows as a free window


def free_windows(lessons, min_minutes: int = WINDOW_MIN) -> dict:
    """Free time between the lessons of each day: event_id of the lesson after the gap -> (gap start, gap end).

    Cancelled lessons take no time; overlapping lessons leave no window; nothing before the first or after
    the last lesson of a day."""
    out, busy = {}, {}   # busy: day -> latest end so far
    for l in sorted((l for l in lessons if l.status != "cancelled"), key=lambda l: l.start):
        last = busy.get(l.day)
        if last is not None and (l.start - last).total_seconds() >= min_minutes * 60:
            out[l.event_id] = (last, l.start)
        busy[l.day] = l.end if last is None else max(last, l.end)
    return out


class Overlap(NamedTuple):
    """Two lessons at once: from the start of the later one until only one of them goes on."""
    start: datetime
    end: datetime
    same_child: bool   # the same child in both: most likely one lesson that is in the calendar twice


def overlaps(lessons) -> dict:
    """Where the lessons of a day overlap: event_id of the later lesson -> Overlap.

    Only a hint for the schedule: pay and the sheet count both lessons. Cancelled lessons take no time, lessons
    back to back do not overlap (as in lessons.clashes)."""
    out, days = {}, {}   # days: day -> its lessons so far
    for l in sorted((l for l in lessons if l.status != "cancelled" and l.end > l.start), key=lambda l: l.start):
        earlier = days.setdefault(l.day, [])
        at_once = [o for o in earlier if o.end > l.start]
        if at_once:
            kids = {m.child_id for o in at_once for m in o.members}
            out[l.event_id] = Overlap(l.start, min(l.end, max(o.end for o in at_once)),
                                      any(m.child_id in kids for m in l.members))
        earlier.append(l)
    return out


def fmt_span(span) -> str:
    """(start, end) -> «1 год 30 хв», «45 хв»."""
    h, m = divmod(int((span[1] - span[0]).total_seconds() // 60), 60)
    return " ".join(part for part in (f"{h} год" if h else "", f"{m} хв" if m else "") if part)


def fmt_hours(value: float) -> str:
    text = f"{value:.2f}".rstrip("0").rstrip(".")
    return text.replace(".", ",")


def fmt_money(value: float) -> str:
    whole = f"{value:,.2f}".replace(",", " ").replace(".", ",")
    return whole[:-3] if whole.endswith(",00") else whole


def week_start(d: date) -> date:
    return d - timedelta(days=d.weekday())
