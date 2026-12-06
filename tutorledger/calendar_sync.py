"""One-way sync: Google Calendar → journal."""
from __future__ import annotations

import html
import re
import sqlite3
from datetime import date, datetime, timezone

from .calendars import user_calendars
from .db import tx
from .google import GoogleClient
from . import lessons
from .ledger import add_months, ensure_title, kyiv_range_utc, month_bounds, tidy_children


def _utc(value: str) -> str:
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


URL_RE = re.compile(r"https?://[^\s<>\"')]+", re.IGNORECASE)
BOARD_HOSTS = ("miro.com", "excalidraw.com", "jamboard.google.com", "app.ziteboard.com", "whiteboard.", "padlet.com")
MEET_HOSTS = ("meet.google.com", "zoom.us", "zoom.com", "teams.microsoft.com", "teams.live.com", "whereby.com",
              "skype.com", "jitsi", "webex.com", "discord.gg", "discord.com")


def extract_links(ev: dict) -> tuple[str, str, str]:
    """(meeting link, board link, location) from a Google Calendar event."""
    meet = ev.get("hangoutLink") or ""
    for ep in (ev.get("conferenceData") or {}).get("entryPoints", []) or []:
        if ep.get("entryPointType") == "video" and ep.get("uri") and not meet:
            meet = ep["uri"]
    location = (ev.get("location") or "").strip()
    text = " ".join([location, html.unescape(ev.get("description") or "")])
    board = ""
    for url in URL_RE.findall(text):
        url = url.rstrip(".,;")
        host = url.split("/")[2].lower() if url.count("/") >= 2 else ""
        if not board and any(h in host for h in BOARD_HOSTS):
            board = url
        elif not meet and any(h in host for h in MEET_HOSTS):
            meet = url
    return meet[:500], board[:500], location[:300]


def sync_window(today: date) -> tuple[date, date]:
    """Previous, current and next month."""
    y, m = add_months(today.year, today.month, -1)
    start, _ = month_bounds(y, m)
    y2, m2 = add_months(today.year, today.month, 1)
    _, end = month_bounds(y2, m2)
    return start, end


def sync_calendar(conn: sqlite3.Connection, user: sqlite3.Row, client: GoogleClient, today: date) -> dict:
    cals = user_calendars(user)
    if not cals:
        raise ValueError("Не вибрано календар у налаштуваннях")
    start, end = sync_window(today)
    a, b = kyiv_range_utc(start, end)
    items: list[dict] = []
    seen_ids: set[str] = set()
    for cal in cals:   # several calendars; one event may be in two of them — take it once
        for ev in client.events(cal["id"], a, b):
            if ev.get("id") not in seen_ids:
                seen_ids.add(ev.get("id"))
                items.append(ev)

    seen: set[str] = set()
    added = changed = 0
    with tx(conn):
        existing = {
            r["event_id"]: r
            for r in conn.execute(
                "SELECT * FROM events WHERE user_id=? AND start_utc>=? AND start_utc<? AND source='calendar'",
                (user["id"], a, b)
            )
        }
        for ev in items:
            if ev.get("status") == "cancelled":
                continue
            s, e = ev.get("start", {}), ev.get("end", {})
            if "dateTime" not in s or "dateTime" not in e:
                continue  # all-day events are not lessons
            title = (ev.get("summary") or "").strip()
            if not title:
                continue
            eid = ev["id"]
            seen.add(eid)
            row = (title, _utc(s["dateTime"]), _utc(e["dateTime"]), *extract_links(ev))
            old = existing.get(eid)
            if old is None:
                added += 1
            elif (old["title"], old["start_utc"], old["end_utc"], old["meet_url"], old["board_url"],
                  old["location"], old["removed"] == 1) != (*row, False):
                changed += 1
            else:
                continue
            conn.execute(
                """INSERT INTO events(user_id, event_id, title, start_utc, end_utc, meet_url, board_url, location, removed)
                   VALUES (?,?,?,?,?,?,?,?,0)
                   ON CONFLICT(user_id, event_id) DO UPDATE SET title=excluded.title,
                     start_utc=excluded.start_utc, end_utc=excluded.end_utc, meet_url=excluded.meet_url,
                     board_url=excluded.board_url, location=excluded.location,
                     removed=CASE WHEN events.removed=2 THEN 2 ELSE 0 END""",   # 2: handed over, stays hidden
                (user["id"], eid, *row),
            )
            ensure_title(conn, user["id"], title)
        removed = [eid for eid, r in existing.items() if eid not in seen and r["removed"] != 1]
        for eid in removed:
            # Marks are not deleted: if the event comes back, they are restored.
            conn.execute("UPDATE events SET removed=1 WHERE user_id=? AND event_id=?", (user["id"], eid))
        tidy_children(conn, user["id"])
        # handed-over lessons follow the calendar; new lessons of handed-over children go to their new teacher
        lessons.follow_calendar(conn, user["id"])
        lessons.apply_transfers(conn, user["id"])
        conn.execute(
            "UPDATE users SET last_cal_sync=datetime('now') WHERE id=?", (user["id"],)
        )
    return {"added": added, "changed": changed, "removed": len(removed), "total": len(seen)}
