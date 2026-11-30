"""Which of the teacher's calendars the journal reads. Several can be chosen; personal ones are not shown needlessly."""
from __future__ import annotations

import json
import re
import sqlite3

from .titles import normalize

SCHOOL_HINT = re.compile(r"вчител|викладач|урок|підготовк|репетитор|клас|математик|англійськ|українськ|"
                         r"історі|фізик|хімі|біологі|інформатик|школ|центр|дпа|нмт|зно", re.IGNORECASE)


def user_calendars(user: sqlite3.Row) -> list[dict]:
    """[{id, name}] of the chosen calendars (also from the old calendar_id field)."""
    keys = user.keys()
    raw = user["calendar_ids"] if "calendar_ids" in keys else None
    if raw:
        try:
            items = json.loads(raw)
            return [i for i in items if isinstance(i, dict) and i.get("id")]
        except ValueError:
            pass
    if user["calendar_id"]:
        return [{"id": user["calendar_id"], "name": user["calendar_name"] or ""}]
    return []


def save_user_calendars(conn: sqlite3.Connection, user_id: int, chosen: list[dict]) -> None:
    chosen = chosen[:8]
    conn.execute(
        "UPDATE users SET calendar_id=?, calendar_name=?, calendar_ids=?, last_cal_sync=NULL WHERE id=?",
        (chosen[0]["id"] if chosen else None,
         ", ".join(c["name"] for c in chosen)[:300] if chosen else None,
         json.dumps(chosen, ensure_ascii=False) if chosen else None, user_id),
    )


def classify(calendars: list[dict], person_name: str) -> tuple[list[dict], list[dict], set[str]]:
    """(look like school calendars, others, ids worth suggesting)."""
    school, other = [], []
    for cal in calendars:
        summary = cal.get("summary", "")
        shared = cal.get("accessRole") in ("reader", "writer", "freeBusyReader")
        if SCHOOL_HINT.search(summary) or (shared and not cal.get("primary")):
            school.append(cal)
        else:
            other.append(cal)
    first = normalize(person_name).split(" ")[0] if person_name else ""
    suggested = set()
    if len(first) >= 3:
        for cal in school:
            words = re.findall(r"[^\W\d_]+", normalize(cal.get("summary", "")))
            if first in words:
                suggested.add(cal["id"])
    school.sort(key=lambda c: (c["id"] not in suggested, c.get("summary", "").casefold()))
    other.sort(key=lambda c: (not c.get("primary"), c.get("summary", "").casefold()))
    return school, other, suggested
