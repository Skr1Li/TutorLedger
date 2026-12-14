"""School statistics for the admin and teacher payroll."""
from __future__ import annotations

import json
import sqlite3
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from . import crypto
from .ledger import (MONTHS, MONTHS_GEN, WEEKDAYS, Lesson, add_months, fmt_hours, last_day, load_lessons, month_bounds,
                     month_report)
from .titles import normalize

HEAT_HOURS = list(range(8, 22))   # 8:00–21:59
HISTORY_DAYS = 730


# --- Payroll -------------------------------------------------------------------------

@dataclass
class Payroll:
    accrued: float        # confirmed pay for the month
    planned: float        # lessons not marked yet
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


# --- Payout details ------------------------------------------------------------------

DETAIL_FIELDS = [("recipient", "Отримувач (ПІБ або ФОП)"), ("iban", "IBAN"), ("card", "Номер картки"),
                 ("bank", "Банк"), ("tax_id", "ІПН / РНОКПП"), ("note", "Примітка")]
# never rendered back into the form: an empty field keeps the saved value
SECRET_DETAILS = ("iban", "card", "tax_id")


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


# --- School statistics -------------------------------------------------------------------

@dataclass
class TeacherStats:
    user: sqlite3.Row
    lessons: int = 0
    done: int = 0
    cancelled: int = 0
    late_paid: int = 0
    unmarked: int = 0
    hours: float = 0.0              # planned + done (without cancelled), teacher hours
    hours_per_week: float = 0.0
    children: int = 0
    trials: int = 0
    trials_converted: int = 0
    unconfirmed: int = 0            # calendar titles not matched to the sheet yet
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
    heat: list[list[int]] = field(default_factory=list)     # 7 days × HEAT_HOURS
    heat_max: int = 0
    trend: list[dict] = field(default_factory=list)          # 6 months


def confirmed_child_ids(conn: sqlite3.Connection, user_id: int, history: list[Lesson]) -> set[int]:
    """Who is really a student: matched to a sheet row (has a full name), on trial, or had a done lesson.
    Other calendar titles («Манікюр», «Екзамен», the teacher's own classes) do not count as children."""
    ids = {r["id"] for r in conn.execute(
        "SELECT id FROM children WHERE user_id=? AND (full_name<>'' OR status='trial')", (user_id,))}
    for lesson in history:
        if lesson.confirmed:
            ids.update(m.child_id for m in lesson.paid_members())
    return ids


def month_children(lessons: list[Lesson], confirmed: set[int]) -> tuple[set[int], set[int]]:
    """(students with lessons this month, titles with lessons this month not yet confirmed as students)."""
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


# --- Busy map (weekday × start hour) ------------------------------------------------------

HEAT_DAYS = ["Понеділок", "Вівторок", "Середа", "Четвер", "П'ятниця", "Субота", "Неділя"]
HEAT_DAYS_IN = ["у понеділок", "у вівторок", "у середу", "у четвер", "у п'ятницю", "у суботу", "у неділю"]


def _dec(x: float) -> str:
    """1.0 → «1», 0.8 → «0,8»."""
    return f"{x:.1f}".rstrip("0").rstrip(".").replace(".", ",") if x else "0"


def heat_view(heat: list[list[int]], year: int, month: int) -> dict:
    """The map for people: not "lessons per month" (a month has 4 or 5 Mondays) but how many lessons on average
    start every week on that day and hour. Plus hints, a per-day total, a legend and a one-sentence takeaway.
    Two layouts: on a wide screen days are rows, on a phone they are columns (row/col and prow/pcol)."""
    ndays = last_day(year, month)
    times = [sum(1 for d in range(1, ndays + 1) if date(year, month, d).weekday() == wd) for wd in range(7)]
    avg = [[v / times[d] for v in row] for d, row in enumerate(heat)]
    top = max((v for row in avg for v in row), default=0.0)
    month_name = MONTHS[month - 1].lower()
    nh = len(HEAT_HOURS)
    cells = []
    for d in range(7):
        for i, h in enumerate(HEAT_HOURS):
            n, v = heat[d][i], avg[d][i]
            a = round(0.15 + 0.85 * v / top, 3) if n and top else 0
            when = f"{HEAT_DAYS[d]}, {h}:00–{h + 1}:00"
            tip = (f"{'≈' if v != int(v) else ''}{_dec(v)} ур. на тиждень\n{when}\n{n} ур. за {month_name}" if n
                   else f"{when}\nбез уроків")
            cls = " ".join(c for c in (
                "k1" if a >= 0.65 else "", "k2" if a >= 0.75 else "",
                "l" if i < 3 else "r" if i > nh - 4 else "",            # a hint near the edge must not stick out of the screen
                "pl" if d < 2 else "pr" if d > 4 else "") if c)
            cells.append({"label": _dec(v) if n else "", "a": a, "tip": tip, "cls": cls, "n": n,
                          "row": d + 2, "col": i + 2, "prow": i + 2, "pcol": d + 2})
    day_avg = [sum(r) for r in avg]                                  # lessons on such a day on average
    hour_week = [sum(avg[d][i] for d in range(7)) for i in range(nh)]  # lessons per week starting at this hour
    if top:
        bd = max(range(7), key=lambda d: day_avg[d])
        bh = max(range(nh), key=lambda i: hour_week[i])
        h = HEAT_HOURS[bh]
        span = f"{h}:00\u2060–\u2060{h + 1}:00"   # «16:00–17:00» must not break across lines
        insight = (f"Найбільше уроків {HEAT_DAYS_IN[bd]} — у середньому {_dec(day_avg[bd])} за день. "
                   f"Найпопулярніший час — {span}: ≈{_dec(hour_week[bh])} ур. на тиждень.")
    else:
        insight = "Цього місяця уроків ще немає."
    return {
        "cells": cells,
        "hours": [{"h": h, "row": 1, "col": i + 2, "prow": i + 2, "pcol": 1} for i, h in enumerate(HEAT_HOURS)],
        "days": [{"long": HEAT_DAYS[d], "short": WEEKDAYS[d], "row": d + 2, "col": 1, "prow": 1, "pcol": d + 2}
                 for d in range(7)],
        "totals": [{"label": _dec(day_avg[d]), "row": d + 2, "col": nh + 2, "prow": nh + 2, "pcol": d + 2}
                   for d in range(7)],
        "total_col": nh + 2,
        "top": _dec(top),
        "legend": [0, 0.36, 0.58, 0.79, 1],
        "insight": insight,
    }


def heat_counts(lessons: list[Lesson]) -> list[list[int]]:
    """How many lessons start on each weekday and hour (as in school_stats: without cancelled ones)."""
    heat = [[0] * len(HEAT_HOURS) for _ in range(7)]
    for l in lessons:
        if l.status != "cancelled" and l.start.hour in HEAT_HOURS:
            heat[l.start.weekday()][HEAT_HOURS.index(l.start.hour)] += 1
    return heat


# --- A teacher's month "like the sheet" ---------------------------------------------------

def teacher_grid(lessons: list[Lesson], year: int, month: int, today: date) -> dict:
    """Rows are students, columns are days of the month, a cell holds hours, as in the «Листопад» tab of the sheet.
    Counted exactly as the journal writes the sheet: cancelled lessons are excluded (except late cancellations by
    the family), absent children are not paid, unmarked lessons are "planned"."""
    ndays = last_day(year, month)
    rep = month_report(lessons, year, month)
    cells: dict[tuple[int, int], dict] = {}
    for l in sorted(lessons, key=lambda x: x.start):
        if (l.day.year, l.day.month) != (year, month) or (l.status == "cancelled" and not l.late_paid):
            continue
        payers = {m.child_id for m in l.paid_members()}
        for m in l.members:
            if m.child_id not in payers:
                continue
            c = cells.setdefault((m.child_id, l.day.day), {"h": 0.0, "kinds": set(), "planned": True, "late": False, "items": []})
            c["h"] += m.hours
            c["kinds"].add("grp" if l.paid_as_group else "ind")
            if not l.planned:
                c["planned"] = False
            late = l.late_paid or (l.status == "done" and m.absent_late)
            c["late"] = c["late"] or late
            state = ("пізнє скасування, оплачується" if late else "заплановано" if l.planned else "проведено")
            c["items"].append(f"{l.start:%H:%M} · {'група' if l.paid_as_group else 'інд.'} · {fmt_hours(m.hours)} год · {state}")
    days = []
    for d in range(1, ndays + 1):
        dd = date(year, month, d)
        days.append({"d": d, "wd": WEEKDAYS[dd.weekday()], "weekend": dd.weekday() >= 5, "today": dd == today})
    rows, day_total = [], [0.0] * ndays
    for ch in rep.children:
        name = ch.full_name or ch.name
        row = []
        for d in range(1, ndays + 1):
            c = cells.get((ch.child_id, d))
            if not c:
                row.append(None)
                continue
            day_total[d - 1] += c["h"]
            kind = "grp" if c["kinds"] == {"grp"} else "ind"
            dd = date(year, month, d)
            row.append({
                "label": fmt_hours(c["h"]),
                "cls": " ".join(x for x in (kind, "planned" if c["planned"] else "done", "late" if c["late"] else "") if x),
                "tip": f"{name} · {d} {MONTHS_GEN[month - 1]}, {WEEKDAYS[dd.weekday()].lower()}\n" + "\n".join(c["items"]),
            })
        rows.append({"child_id": ch.child_id, "name": name, "grade": ch.grade, "no_pib": not ch.full_name, "cells": row,
                     "hours": round(ch.hours_ind + ch.hours_grp, 2), "planned_hours": round(ch.planned_hours, 2),
                     "amount": ch.amount, "planned_amount": ch.planned_amount,
                     "parent_amount": round(ch.revenue, 2), "parent_planned": round(ch.revenue_planned, 2)})
    lessons_month = [l for l in lessons if (l.day.year, l.day.month) == (year, month)]
    return {
        "days": days, "rows": rows,
        "day_total": [fmt_hours(round(x, 2)) if x else "" for x in day_total],
        "earned": rep.earned, "planned": rep.planned,
        "revenue": rep.revenue, "revenue_planned": rep.revenue_planned, "school": rep.school,
        "hours": round(sum(r["hours"] for r in rows), 2), "planned_hours": round(sum(r["planned_hours"] for r in rows), 2),
        "lessons": sum(1 for l in lessons_month if l.status != "cancelled"),
        "done": sum(1 for l in lessons_month if l.status == "done"),
        "cancelled": sum(1 for l in lessons_month if l.status == "cancelled"),
    }


# --- "Needs attention": unmarked lessons, students who stopped coming, frequent cancellations -------

GONE_AFTER_DAYS = 14      # this many days have passed since the last done lesson, and there are no new lessons
GONE_LOOKBACK_DAYS = 60   # …and the child attended no earlier than this many days ago (older ones are not mentioned)
CANCEL_WINDOW_DAYS = 30   # cancellations and absences are counted over the last 30 days
CANCEL_MIN = 2


def _teachers(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute("SELECT * FROM users WHERE calendar_id IS NOT NULL ORDER BY name COLLATE NOCASE, email").fetchall()


def attention(conn: sqlite3.Connection, now: datetime) -> dict:
    """What the admin should check today (regardless of the month being viewed)."""
    today = now.date()
    start = today - timedelta(days=GONE_LOOKBACK_DAYS + 31)
    end = today + timedelta(days=45)            # planned lessons ahead — so someone who is still coming is not counted as "gone"
    unmarked, gone, cancels = [], [], []
    for u in _teachers(conn):
        lessons = load_lessons(conn, u, start, end)
        past = [l for l in lessons if l.status is None and l.end < now]
        if past:
            unmarked.append({"teacher": u, "count": len(past), "oldest": min(l.day for l in past)})
        last_seen: dict[int, date] = {}
        who: dict[int, str] = {}
        for l in lessons:
            if l.status != "done":
                continue
            for m in l.paid_members():
                if m.status == "declined":
                    continue
                if l.day > last_seen.get(m.child_id, date.min):
                    last_seen[m.child_id] = l.day
                    who[m.child_id] = m.full_name or m.name
        handed = {r[0] for r in conn.execute("SELECT child_id FROM transfers WHERE from_user=?", (u["id"],))}
        archived = {r[0] for r in conn.execute("SELECT id FROM children WHERE user_id=? AND archived<>''", (u["id"],))}
        for cid, seen in last_seen.items():
            if cid in handed or cid in archived:   # handed over (lessons.py) or taken off the list — not gone
                continue
            days = (today - seen).days
            if not GONE_AFTER_DAYS <= days <= GONE_LOOKBACK_DAYS:
                continue
            later = any(l.day > seen and l.status != "cancelled" and any(m.child_id == cid for m in l.members) for l in lessons)
            if not later:
                gone.append({"teacher": u, "child_id": cid, "name": who[cid], "last": seen, "days": days})
        missed: dict[int, dict] = {}
        for l in lessons:
            if not (today - timedelta(days=CANCEL_WINDOW_DAYS) <= l.day <= today):
                continue
            hit = []
            if l.status == "cancelled" and l.cancelled_by in ("student", "parents"):
                hit = [(m, l.late) for m in l.members]
            elif l.status == "done" and l.is_group:
                hit = [(m, m.absent_late) for m in l.members if m.absent]
            for m, late in hit:
                x = missed.setdefault(m.child_id, {"teacher": u, "child_id": m.child_id, "name": m.full_name or m.name,
                                                   "count": 0, "late": 0})
                x["count"] += 1
                x["late"] += int(late)
        cancels += [x for x in missed.values() if x["count"] >= CANCEL_MIN]
    gone.sort(key=lambda x: x["last"])
    cancels.sort(key=lambda x: (-x["count"], -x["late"], x["name"]))
    unmarked.sort(key=lambda x: x["oldest"])
    return {"unmarked": unmarked, "unmarked_total": sum(x["count"] for x in unmarked),
            "gone": gone, "cancels": cancels[:10]}


# Sorting of the teachers table on the stats page: key → (label, function)
TEACHER_SORTS = {
    "name": ("за ім'ям", lambda t: ((t.user["name"] or t.user["email"]).casefold(),)),
    "unmarked": ("спершу з непозначеними", lambda t: (-t.unmarked, (t.user["name"] or "").casefold())),
    "unpaid": ("спершу з невиплаченою ЗП", lambda t: (-(t.payroll.remaining if t.payroll else 0), (t.user["name"] or "").casefold())),
    "hours": ("за годинами на тиждень", lambda t: (-t.hours_per_week, (t.user["name"] or "").casefold())),
    "pay": ("за ЗП", lambda t: (-t.earned, (t.user["name"] or "").casefold())),
}


@dataclass
class ChildSummary:
    done: int = 0          # lessons the child attended
    hours: float = 0.0
    missed: int = 0        # absent from a group lesson
    cancelled: int = 0
    unmarked: int = 0      # past lessons the teacher has not marked yet


def child_summary(items) -> ChildSummary:
    """Totals for the child page over (lesson, member) pairs of past lessons."""
    s = ChildSummary()
    for l, m in items:
        if l.status == "done" and m.absent:
            s.missed += 1          # not at a group lesson (even if they cancelled late and it is paid)
        elif l.status == "done":
            s.done += 1
            s.hours += m.hours
        elif l.status == "cancelled":
            s.cancelled += 1
        else:
            s.unmarked += 1
    s.hours = round(s.hours, 2)
    return s


LOG_GAP = timedelta(minutes=30)   # changes further apart than this are separate sittings


def log_batches(items: list[dict], gap: timedelta = LOG_GAP) -> list[dict]:
    """Groups the change log (newest first) into sittings: one person's changes in one teacher's journal, one after
    another on the same day, no more than `gap` apart. A teacher marking the whole week at 22:00 becomes one card
    with a button instead of a screenful of identical rows."""
    batches: list[dict] = []
    for x in items:
        b = batches[-1] if batches else None
        key = (x["when"].date(), x["who"], x["by_admin"], x["owner"])
        if b and b["key"] == key and b["items"][-1]["when"] - x["when"] <= gap:
            b["items"].append(x)
        else:
            batches.append({"key": key, "items": [x]})
    for b in batches:
        its = b["items"]
        titles: list[str] = []
        for x in its:
            if x["title"] not in titles:
                titles.append(x["title"])
        b.update(first=its[-1]["when"], last=its[0]["when"], who=its[0]["who"], by_admin=its[0]["by_admin"],
                 owner=its[0]["owner"], titles=titles,
                 done=sum(x["status"] == "done" for x in its), cancelled=sum(x["status"] == "cancelled" for x in its))
        b["unmarked"] = len(its) - b["done"] - b["cancelled"]
    return batches
