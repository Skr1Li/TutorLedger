"""What the parents have paid (admin only; asked by the owner 2026-12-16).

- What is owed comes from the same month report as everywhere else (`ChildMonth.revenue`: parent price × hours of
  confirmed lessons), so this page, /admin and /admin/load always show the same sums.
- The parents pay the school, not a teacher: one payer is one school student (`children.student_id`) with the lessons
  of all their teachers together. A child without a school link is a payer of its own.
- A payment is money with a date, not tied to a month: it covers the oldest unpaid month first. So paying for a month,
  in advance or in parts all work without extra settings; what is left over is «наперед».
- `parents_since` (app_settings) is the month the accounting starts from: earlier lessons are not a debt, they were
  paid before the journal knew about payments. Set once to the month this feature first ran; the admin can change it.
- A payment is stored with the teacher's child it was recorded for and found through the school student, so linking,
  renaming or merging students needs nothing here; `merge_children` moves the payments of a merged child.
"""
from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass, field
from datetime import date

from .ledger import MONTHS, add_months, fmt_hours, fmt_money, load_lessons, month_bounds, month_report

SINCE_KEY = "parents_since"
MAX_AMOUNT = 1_000_000
METHODS = ["картка", "готівка", "рахунок", "інше"]
STATUS_LABELS = {"none": "—", "unpaid": "не оплачено", "partial": "частково", "paid": "оплачено"}

Month = tuple[int, int]


def since(conn: sqlite3.Connection) -> Month:
    r = conn.execute("SELECT value FROM app_settings WHERE key=?", (SINCE_KEY,)).fetchone()
    return int(r["value"][:4]), int(r["value"][5:7])


def set_since(conn: sqlite3.Connection, year: int, month: int) -> None:
    conn.execute("INSERT INTO app_settings(key, value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                 (SINCE_KEY, f"{year}-{month:02d}"))


@dataclass
class Payer:
    key: str
    name: str = ""                                   # short name, for the message to the parents
    full_name: str = ""
    grade: str = ""
    children: dict[int, int] = field(default_factory=dict)      # child_id → the teacher it belongs to
    teachers: list[str] = field(default_factory=list)
    before: float = 0.0                              # owed for the months before the one shown
    charged: float = 0.0                             # owed for the month shown (confirmed lessons)
    planned: float = 0.0                             # its lessons that are not marked yet
    after: float = 0.0                               # owed for later months, up to the current one
    hours: float = 0.0
    dates: list[date] = field(default_factory=list)
    late_dates: list[date] = field(default_factory=list)
    payments: list[sqlite3.Row] = field(default_factory=list)

    @property
    def child_id(self) -> int:
        """The child a new payment is recorded for."""
        return min(self.children)

    @property
    def paid(self) -> float:
        return round(sum(p["amount"] for p in self.payments), 2)

    @property
    def debt_before(self) -> float:
        return round(max(self.before - self.paid, 0), 2)

    @property
    def covered(self) -> float:
        """How much of the month shown is paid: the money left after the earlier months."""
        return round(min(max(self.paid - self.before, 0), self.charged), 2)

    @property
    def due(self) -> float:
        """The part of the month shown that is not paid."""
        return round(self.charged - self.covered, 2)

    @property
    def to_pay(self) -> float:
        return round(self.debt_before + self.due, 2)

    @property
    def advance(self) -> float:
        return round(max(self.paid - self.before - self.charged - self.after, 0), 2)

    @property
    def status(self) -> str:
        if self.to_pay > 0:
            return "partial" if self.covered > 0 else "unpaid"
        return "paid" if self.charged > 0 else "none"


@dataclass
class Overview:
    year: int
    month: int
    since: Month
    payers: list[Payer]
    received: float                                  # money that came in during the month shown

    def total(self, what: str) -> float:
        return round(sum(getattr(p, what) for p in self.payers), 2)

    @property
    def debtors(self) -> list[Payer]:
        return [p for p in self.payers if p.to_pay > 0]


def overview(conn: sqlite3.Connection, year: int, month: int, today: date) -> Overview:
    """Every payer with lessons, a debt or an advance in the month shown. Payments count up to now, whatever month is
    shown: looking back at November answers «is November paid», also when it was paid in December."""
    shown, first = (year, month), since(conn)
    last = max(shown, (today.year, today.month))
    links = {r["id"]: r for r in conn.execute("SELECT id, user_id, name, full_name, grade, student_id FROM children")}
    key_of = {cid: f"s{r['student_id']}" if r["student_id"] else f"c{cid}" for cid, r in links.items()}
    payers: dict[str, Payer] = {}

    def payer(cid: int) -> Payer:
        r, key = links[cid], key_of[cid]
        p = payers.setdefault(key, Payer(key))
        p.children[cid] = r["user_id"]
        p.name, p.full_name, p.grade = p.name or r["name"], p.full_name or r["full_name"], p.grade or r["grade"]
        return p

    if first <= last:
        start, end = month_bounds(*first)[0], month_bounds(*last)[1]
        # everyone who has lessons, also a teacher who is no longer on the access list
        for u in conn.execute("SELECT * FROM users WHERE id IN (SELECT user_id FROM events) ORDER BY id").fetchall():
            months: dict[Month, list] = {}
            for lesson in load_lessons(conn, u, start, end):
                months.setdefault((lesson.day.year, lesson.day.month), []).append(lesson)
            for ym, lessons in months.items():
                for cm in month_report(lessons, *ym).children:
                    p = payer(cm.child_id)
                    if ym < shown:
                        p.before += cm.revenue
                    elif ym > shown:
                        p.after += cm.revenue
                    else:
                        p.charged += cm.revenue
                        p.planned += cm.revenue_planned
                        p.hours += cm.hours_ind + cm.hours_grp
                        p.dates += cm.done_dates
                        p.late_dates += cm.late_dates
                        who = u["name"] or u["email"]
                        if who not in p.teachers:
                            p.teachers.append(who)
    received = 0.0
    for r in conn.execute("SELECT * FROM parent_payments ORDER BY paid_on, id").fetchall():
        payer(r["child_id"]).payments.append(r)
        if r["paid_on"][:7] == f"{year}-{month:02d}":
            received += r["amount"]
    out = []
    for p in payers.values():
        p.before, p.charged, p.planned, p.after = (round(v, 2) for v in (p.before, p.charged, p.planned, p.after))
        if p.charged or p.planned or p.to_pay or p.advance:
            out.append(p)
    out.sort(key=lambda p: (p.full_name or p.name).casefold())
    return Overview(year, month, first, out, round(received, 2))


def debts(conn: sqlite3.Connection, today: date) -> list[Payer]:
    """Who owes for the months that are already over, the largest debt first (the card on /admin)."""
    late = [p for p in overview(conn, today.year, today.month, today).payers if p.debt_before > 0]
    return sorted(late, key=lambda p: -p.debt_before)


def add_payment(conn: sqlite3.Connection, child_id: int, amount: float, paid_on: date, method: str, note: str,
                by: str) -> None:
    conn.execute("INSERT INTO parent_payments(child_id, amount, paid_on, method, note, created_by) VALUES (?,?,?,?,?,?)",
                 (child_id, round(amount, 2), paid_on.isoformat(), method[:40], note.strip()[:300], by))


def _days(dates: list[date]) -> str:
    return ", ".join(f"{d:%d.%m}" for d in sorted(set(dates)))


def reminder(p: Payer, year: int, month: int) -> str:
    """A ready message for the parents; the admin reads and edits it before sending. First name only, no surname."""
    name = re.sub(r"\s*\d+\s*(клас|кл\.?)?$", "", p.name).strip() or p.name      # «Остап 7 клас» → «Остап»
    lines = [f"Добрий день! Нагадуємо про оплату занять: {name}."]
    if p.charged:
        line = f"{MONTHS[month - 1]}: "
        if p.dates:
            line += f"заняття {_days(p.dates)}"
        if p.late_dates:
            line += ("; " if p.dates else "") + f"пізнє скасування {_days(p.late_dates)}"
        lines.append(f"{line} — {fmt_hours(p.hours)} год, {fmt_money(p.charged)} грн.")
    if p.debt_before:
        lines.append(f"Борг за попередні місяці: {fmt_money(p.debt_before)} грн.")
    if p.covered:
        lines.append(f"Уже сплачено за {MONTHS[month - 1].lower()}: {fmt_money(p.covered)} грн.")
    lines.append(f"До сплати: {fmt_money(p.to_pay)} грн. Дякуємо!")
    return "\n".join(lines)


def month_choices(today: date, chosen: Month, back: int = 12) -> list[Month]:
    """Months offered as the start of the accounting: the last year, the current month and the next one."""
    months = {add_months(today.year, today.month, -i) for i in range(-1, back)} | {chosen}
    return sorted(months, reverse=True)
