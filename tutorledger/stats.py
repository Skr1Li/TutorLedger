"""Статистика школи для адміністратора та облік виплат вчителям."""
from __future__ import annotations

import json
import sqlite3
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, timedelta

from . import crypto
from .ledger import Lesson, add_months, load_lessons, month_bounds, month_report
from .titles import normalize

HEAT_HOURS = list(range(8, 22))   # 8:00–21:59
HISTORY_DAYS = 730


# --- Виплати ---------------------------------------------------------------------

@dataclass
class Payroll:
    accrued: float        # підтверджена ЗП за місяць
    planned: float        # ще не позначені уроки
    paid: float
    payouts: list[sqlite3.Row]

    @property
    def remaining(self) -> float:
        return round(self.accrued - self.paid, 2)

    @property
    def status(self) -> str:
        if self.accrued <= 0 and self.paid <= 0:
            return "none"
        if self.paid <= 0:
            return "unpaid"
        if self.paid + 0.005 < self.accrued:
            return "partial"
        return "paid"


STATUS_LABELS = {"none": "—", "unpaid": "не виплачено", "partial": "частково", "paid": "виплачено"}


def payroll(conn: sqlite3.Connection, user: sqlite3.Row, year: int, month: int,
            lessons: list[Lesson] | None = None) -> Payroll:
    if lessons is None:
        start, end = month_bounds(year, month)
        lessons = load_lessons(conn, user, start, end)
    rep = month_report(lessons, year, month)
    rows = conn.execute(
        "SELECT * FROM payouts WHERE user_id=? AND year=? AND month=? ORDER BY paid_on, id",
        (user["id"], year, month),
    ).fetchall()
    return Payroll(rep.earned, rep.planned, round(sum(r["amount"] for r in rows), 2), rows)


# --- Реквізити -------------------------------------------------------------------

DETAIL_FIELDS = [("recipient", "Отримувач (ПІБ або ФОП)"), ("iban", "IBAN"), ("card", "Номер картки"),
                 ("bank", "Банк"), ("tax_id", "ІПН / РНОКПП"), ("note", "Примітка")]


def read_details(secret: str, user: sqlite3.Row) -> dict[str, str]:
    raw = user["payout_details"]
    if not raw:
        return {}
    text = crypto.decrypt(secret, raw)
    try:
        return json.loads(text) if text else {}
    except ValueError:
        return {}


def write_details(secret: str, data: dict[str, str]) -> str | None:
    clean = {k: " ".join(str(data.get(k, "")).split())[:120] for k, _ in DETAIL_FIELDS}
    if not any(clean.values()):
        return None
    return crypto.encrypt(secret, json.dumps(clean, ensure_ascii=False))


def mask(value: str) -> str:
    digits = "".join(ch for ch in value if ch.isalnum())
    if len(digits) <= 4:
        return "•" * len(digits)
    return "•••• " + digits[-4:]


# --- Статистика школи ---------------------------------------------------------------

@dataclass
class TeacherStats:
    user: sqlite3.Row
    lessons: int = 0
    done: int = 0
    cancelled: int = 0
    late_paid: int = 0
    unmarked: int = 0
    hours: float = 0.0              # заплановані + проведені (без скасованих), години вчителя
    hours_per_week: float = 0.0
    children: int = 0
    trials: int = 0
    trials_converted: int = 0
    unconfirmed: int = 0            # назви з календаря, ще не зіставлені з таблицею
    online: int = 0
    offline: int = 0
    earned: float = 0.0
    planned: float = 0.0
    revenue: float = 0.0
    school: float = 0.0
    payroll: Payroll | None = None


@dataclass
class SchoolStats:
    year: int
    month: int
    teachers: list[TeacherStats]
    children_total: int = 0
    children_new: int = 0
    children_unconfirmed: int = 0
    lessons: int = 0
    done: int = 0
    cancelled: int = 0
    late_paid: int = 0
    unmarked: int = 0
    hours: float = 0.0
    revenue: float = 0.0
    revenue_planned: float = 0.0
    earned: float = 0.0
    planned: float = 0.0
    school: float = 0.0
    paid_out: float = 0.0
    cancelled_by: Counter = field(default_factory=Counter)
    cancelled_late: int = 0
    online: int = 0
    offline: int = 0
    unknown_format: int = 0
    trials: int = 0
    trials_converted: int = 0
    avg_group: float = 0.0
    heat: list[list[int]] = field(default_factory=list)     # 7 днів × HEAT_HOURS
    heat_max: int = 0
    trend: list[dict] = field(default_factory=list)          # 6 місяців


def confirmed_child_ids(conn: sqlite3.Connection, user_id: int, history: list[Lesson]) -> set[int]:
    """Хто справді учень: зіставлений з рядком таблиці (є ПІБ), пробний або мав проведений урок.
    Решта назв з календаря («Манікюр», «Екзамен», власні пари) дітьми не рахуються."""
    ids = {r["id"] for r in conn.execute(
        "SELECT id FROM children WHERE user_id=? AND (full_name<>'' OR status='trial')", (user_id,))}
    for lesson in history:
        if lesson.confirmed:
            ids.update(m.child_id for m in lesson.paid_members())
    return ids


def month_children(lessons: list[Lesson], confirmed: set[int]) -> tuple[set[int], set[int]]:
    """(учні з уроками цього місяця, назви з уроками цього місяця, які ще не підтверджені як учні)."""
    real, unknown = set(), set()
    for lesson in lessons:
        if lesson.status == "cancelled" and not lesson.late_paid:
            continue
        for m in lesson.members:
            (real if m.child_id in confirmed else unknown).add(m.child_id)
    return real, unknown


def _child_key(user_id: int, m) -> str:
    return normalize(m.full_name) if m.full_name.strip() else f"{user_id}:{m.child_id}"


def school_stats(conn: sqlite3.Connection, year: int, month: int, now) -> SchoolStats:
    users = conn.execute("SELECT * FROM users ORDER BY name COLLATE NOCASE, email").fetchall()
    m_start, m_end = month_bounds(year, month)
    hist_start = m_start - timedelta(days=HISTORY_DAYS)
    trend_months = [add_months(year, month, -i) for i in range(5, -1, -1)]
    st = SchoolStats(year, month, [], heat=[[0] * len(HEAT_HOURS) for _ in range(7)])
    trend: dict[tuple[int, int], dict] = {ym: {"revenue": 0.0, "earned": 0.0, "school": 0.0, "hours": 0.0}
                                          for ym in trend_months}
    children_month: set[str] = set()
    first_seen: dict[str, date] = {}
    group_sizes: list[int] = []
    weeks = max((m_end - m_start).days / 7, 1)

    for u in users:
        everything = load_lessons(conn, u, hist_start, m_end)
        if not everything and u["role"] == "admin":
            continue
        ts = TeacherStats(u)
        month_lessons = [l for l in everything if m_start <= l.day < m_end]
        confirmed = confirmed_child_ids(conn, u["id"], everything)
        for l in everything:
            if l.status == "cancelled" and not l.late_paid:
                continue
            for m in l.members:
                if m.child_id not in confirmed:
                    continue
                key = _child_key(u["id"], m)
                if key not in first_seen or l.day < first_seen[key]:
                    first_seen[key] = l.day
            ym = (l.day.year, l.day.month)
            if ym in trend and l.confirmed:
                trend[ym]["revenue"] += l.parent_amount
                trend[ym]["earned"] += l.amount
                trend[ym]["school"] += l.school_amount
                trend[ym]["hours"] += l.duration_hours
        teacher_children: set[str] = set()
        trial_children: dict[int, str] = {}
        for l in month_lessons:
            ts.lessons += 1
            if l.status == "done":
                ts.done += 1
            elif l.status == "cancelled":
                ts.cancelled += 1
                st.cancelled_by[l.cancelled_by or ""] += 1
                st.cancelled_late += int(l.late)
                ts.late_paid += int(l.late_paid)
            elif l.end < now:
                ts.unmarked += 1
            if l.status != "cancelled":
                ts.hours += l.duration_hours
                d, h = l.start.weekday(), l.start.hour
                if h in HEAT_HOURS:
                    st.heat[d][HEAT_HOURS.index(h)] += 1
                if l.format == "online":
                    ts.online += 1
                elif l.format == "offline":
                    ts.offline += 1
                else:
                    st.unknown_format += 1
                if l.is_group:
                    group_sizes.append(len([m for m in l.members if not m.absent]) if l.status == "done"
                                       else len(l.members))
            if l.status != "cancelled" or l.late_paid:
                for m in l.members:
                    if m.child_id not in confirmed:
                        continue
                    key = _child_key(u["id"], m)
                    teacher_children.add(key)
                    children_month.add(key)
            if l.trial:
                for m in l.members:
                    trial_children[m.child_id] = m.status
        ts.children = len(teacher_children)
        ts.unconfirmed = len(month_children(month_lessons, confirmed)[1])
        st.children_unconfirmed += ts.unconfirmed
        ts.trials = len(trial_children)
        ts.trials_converted = sum(1 for s in trial_children.values() if s == "regular")
        ts.hours = round(ts.hours, 2)
        ts.hours_per_week = round(ts.hours / weeks, 1)
        rep = month_report(month_lessons, year, month)
        ts.earned, ts.planned, ts.revenue, ts.school = rep.earned, rep.planned, rep.revenue, rep.school
        ts.payroll = payroll(conn, u, year, month, month_lessons)
        st.teachers.append(ts)

        st.lessons += ts.lessons
        st.done += ts.done
        st.cancelled += ts.cancelled
        st.late_paid += ts.late_paid
        st.unmarked += ts.unmarked
        st.hours += ts.hours
        st.revenue += rep.revenue
        st.revenue_planned += rep.revenue_planned
        st.earned += rep.earned
        st.planned += rep.planned
        st.school += rep.school
        st.paid_out += ts.payroll.paid
        st.online += ts.online
        st.offline += ts.offline
        st.trials += ts.trials
        st.trials_converted += ts.trials_converted

    st.children_total = len(children_month)
    st.children_new = sum(1 for k in children_month if m_start <= first_seen.get(k, m_start) < m_end)
    st.avg_group = round(sum(group_sizes) / len(group_sizes), 1) if group_sizes else 0.0
    st.heat_max = max((v for row in st.heat for v in row), default=0)
    for name in ("hours", "revenue", "revenue_planned", "earned", "planned", "school", "paid_out"):
        setattr(st, name, round(getattr(st, name), 2))
    st.trend = [{"year": y, "month": m, **{k: round(v, 2) for k, v in trend[(y, m)].items()}}
                for (y, m) in trend_months]
    return st
