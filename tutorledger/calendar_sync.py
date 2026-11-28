"""Синхронізація в один бік: Google Календар → журнал."""
from __future__ import annotations

import sqlite3
from datetime import date, datetime, timezone

from .db import tx
from .google import GoogleClient
from .ledger import add_months, ensure_title, kyiv_range_utc, month_bounds


def _utc(value: str) -> str:
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def sync_window(today: date) -> tuple[date, date]:
    """Попередній, поточний і наступний місяць."""
    y, m = add_months(today.year, today.month, -1)
    start, _ = month_bounds(y, m)
    y2, m2 = add_months(today.year, today.month, 1)
    _, end = month_bounds(y2, m2)
    return start, end


def sync_calendar(conn: sqlite3.Connection, user: sqlite3.Row, client: GoogleClient, today: date) -> dict:
    if not user["calendar_id"]:
        raise ValueError("Не вибрано календар у налаштуваннях")
    start, end = sync_window(today)
    a, b = kyiv_range_utc(start, end)
    items = client.events(user["calendar_id"], a, b)

    seen: set[str] = set()
    added = changed = 0
    with tx(conn):
        existing = {
            r["event_id"]: r
            for r in conn.execute(
                "SELECT * FROM events WHERE user_id=? AND start_utc>=? AND start_utc<?", (user["id"], a, b)
            )
        }
        for ev in items:
            if ev.get("status") == "cancelled":
                continue
            s, e = ev.get("start", {}), ev.get("end", {})
            if "dateTime" not in s or "dateTime" not in e:
                continue  # події на весь день — не уроки
            title = (ev.get("summary") or "").strip()
            if not title:
                continue
            eid = ev["id"]
            seen.add(eid)
            row = (title, _utc(s["dateTime"]), _utc(e["dateTime"]))
            old = existing.get(eid)
            if old is None:
                added += 1
            elif (old["title"], old["start_utc"], old["end_utc"], old["removed"]) != (*row, 0):
                changed += 1
            else:
                continue
            conn.execute(
                """INSERT INTO events(user_id, event_id, title, start_utc, end_utc, removed)
                   VALUES (?,?,?,?,?,0)
                   ON CONFLICT(user_id, event_id) DO UPDATE SET title=excluded.title,
                     start_utc=excluded.start_utc, end_utc=excluded.end_utc, removed=0""",
                (user["id"], eid, *row),
            )
            ensure_title(conn, user["id"], title)
        removed = [eid for eid, r in existing.items() if eid not in seen and not r["removed"]]
        for eid in removed:
            # Позначки не видаляємо: якщо подію повернуть, вони відновляться.
            conn.execute("UPDATE events SET removed=1 WHERE user_id=? AND event_id=?", (user["id"], eid))
        conn.execute(
            "UPDATE users SET last_cal_sync=datetime('now') WHERE id=?", (user["id"],)
        )
    return {"added": added, "changed": changed, "removed": len(removed), "total": len(seen)}
