"""Teacher rates by month (decided with the owner 2026-12-08).

A change made by the admin applies from the 1st of the month it was made in (Kyiv time) and to every later
month; earlier months keep the rates they had. A second change in the same month replaces the first.
`users.rate_ind/rate_grp/share_pct` always hold the current rates; the `rates` table holds the history:
one row per month a change took effect in, plus a base row with month '' — the rates before the first change.
"""
from __future__ import annotations

import sqlite3
from datetime import date
from typing import NamedTuple


class Rates(NamedTuple):
    ind: float          # teacher pay per hour, individual lesson
    grp: float          # teacher pay per hour per child, pair/group lesson
    share_pct: float    # the school's share of the parent price, %


def month_key(year: int, month: int) -> str:
    return f"{year:04d}-{month:02d}"


def current(user: sqlite3.Row) -> Rates:
    share = user["share_pct"] if "share_pct" in user.keys() else 50
    return Rates(float(user["rate_ind"]), float(user["rate_grp"]), float(share))


def timeline(conn: sqlite3.Connection, user_id: int) -> list[tuple[str, Rates]]:
    return [
        (r["month"], Rates(r["rate_ind"], r["rate_grp"], r["share_pct"]))
        for r in conn.execute(
            "SELECT month, rate_ind, rate_grp, share_pct FROM rates WHERE user_id=? ORDER BY month", (user_id,)
        )
    ]


def pick(tl: list[tuple[str, Rates]], user: sqlite3.Row, year: int, month: int) -> Rates:
    """The rates of a month: the latest change made in it or before it. A month before every row (not possible
    through the admin form, which writes the base row first) takes the earliest row; no history — the user's."""
    if not tl:
        return current(user)
    key = month_key(year, month)
    chosen = tl[0][1]
    for m, r in tl:
        if m > key:
            break
        chosen = r
    return chosen


def for_month(conn: sqlite3.Connection, user: sqlite3.Row, year: int, month: int) -> Rates:
    return pick(timeline(conn, user["id"]), user, year, month)


def change(conn: sqlite3.Connection, user: sqlite3.Row, new: Rates, today: date, by: str) -> bool:
    """Records new rates from the 1st of `today`'s month. Returns False when nothing changed.
    The caller holds the transaction."""
    old = current(user)
    if new == old:
        return False
    if not conn.execute("SELECT 1 FROM rates WHERE user_id=? LIMIT 1", (user["id"],)).fetchone():
        conn.execute("INSERT INTO rates(user_id, month, rate_ind, rate_grp, share_pct, created_by) VALUES (?,?,?,?,?,?)",
                     (user["id"], "", *old, by))
    conn.execute(
        "INSERT INTO rates(user_id, month, rate_ind, rate_grp, share_pct, created_by) VALUES (?,?,?,?,?,?) "
        "ON CONFLICT(user_id, month) DO UPDATE SET rate_ind=excluded.rate_ind, rate_grp=excluded.rate_grp, "
        "share_pct=excluded.share_pct, created_by=excluded.created_by, created_at=datetime('now')",
        (user["id"], month_key(today.year, today.month), *new, by),
    )
    conn.execute("UPDATE users SET rate_ind=?, rate_grp=?, share_pct=? WHERE id=?", (*new, user["id"]))
    return True
