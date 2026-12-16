"""Lessons that do not come from Google Calendar (decided with the owner 2026-12-06).

- Manual lessons: a teacher (or an admin in a teacher's journal) adds a lesson — once, or weekly until a date — and
  picks the children: the teacher's own or new ones. Stored as events with source='manual', event_id 'm:…'.
- Moving a manual lesson to another time, alone or with the later ones of its weekly series (asked 2026-12-16).
  Overlaps with the teacher's other lessons are only a warning (`clashes`): two children at once may be on purpose.
- Handing a lesson over (a substitute): the admin gives one unmarked lesson to another teacher. The lesson gets a
  copy in that teacher's journal (source='moved', event_id 'mv:…'), the original is hidden with removed=2, so the
  calendar sync keeps it hidden and moves the copy when the calendar moves the lesson. Pay goes to whoever has it.
- Handing a child over (`transfers`): from a date on, the child's own lessons (where the child is alone) in the old
  teacher's calendar go to the new teacher, also those the calendar adds later. Group lessons stay — the admin is
  told how many. History (done lessons, pay) stays with the old teacher; the new one gets the child linked to the
  same school student, so profile, contacts and «Минулого разу» carry over.

Children of a lesson are named in its title, like calendar lessons, so pay, the sheet and statistics treat these
lessons exactly like the others. Names are unique per teacher (`ledger.tidy_children` merges namesakes).
"""
from __future__ import annotations

import secrets
import sqlite3
from datetime import date, datetime, timedelta, timezone

from . import school
from .config import KYIV
from .ledger import Lesson, ensure_title, find_or_create_child, load_lessons
from .titles import is_trial, normalize, parse_title

MAX_WEEKS = 26        # a weekly lesson is created at most half a year ahead
MAX_MINUTES = 6 * 60


class LessonError(ValueError):
    """A request that cannot be done; the text is shown to the user."""


def _utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _local(utc: str) -> datetime:
    return datetime.fromisoformat(utc.replace("Z", "+00:00")).astimezone(KYIV)


def title_for(names: list[str]) -> str:
    """«Аня», «Аня та Петро», «Аня, Петро та Іра» — the form the title parser reads back as these children."""
    names = [n.strip() for n in names if n.strip()]
    if len(names) <= 1:
        return names[0] if names else ""
    return ", ".join(names[:-1]) + " та " + names[-1]


def check_names(names: list[str]) -> None:
    for n in names:
        parsed = parse_title(n)
        if len(parsed) != 1 or normalize(parsed[0].name) != normalize(n) or "(" in n:
            raise LessonError(f"Ім'я «{n}» не підходить: лише ім'я (і клас), без ком, «та» і дужок")


def child_for_student(conn: sqlite3.Connection, user_id: int, student_id: int) -> int:
    """This teacher's child for a school student. A namesake of this teacher without a school link is that child
    (names are unique per teacher); one linked to another student is a real namesake — then the new child is
    named with its surname so the two titles differ."""
    student_id = school.resolve(conn, student_id)
    row = conn.execute("SELECT id FROM children WHERE user_id=? AND student_id=?", (user_id, student_id)).fetchone()
    if row:
        return row["id"]
    s = conn.execute("SELECT * FROM students WHERE id=?", (student_id,)).fetchone()
    name = s["name"] or s["full_name"]
    same = next((r for r in conn.execute("SELECT id, name, student_id FROM children WHERE user_id=?", (user_id,))
                 if normalize(r["name"]) == normalize(name)), None)
    if same is not None and same["student_id"] is None:
        conn.execute("UPDATE children SET student_id=? WHERE id=?", (student_id, same["id"]))
        school.pull(conn, student_id)
        return same["id"]
    if same is not None:
        surname = (s["full_name"] or "").split()[0] if s["full_name"] else ""
        name = f"{name} {surname}".strip() if surname else f"{name} {student_id}"
    cid = conn.execute("INSERT INTO children(user_id, name, student_id) VALUES (?,?,?)",
                       (user_id, name, student_id)).lastrowid
    school.pull(conn, student_id)
    return cid


def child_like(conn: sqlite3.Connection, user_id: int, src: sqlite3.Row) -> int:
    """`user_id`'s child for another teacher's child `src`: through the school student when there is one,
    otherwise by name (a new child keeps the grade)."""
    if src["student_id"]:
        return child_for_student(conn, user_id, src["student_id"])
    cid = find_or_create_child(conn, user_id, src["name"])
    if src["grade"]:
        conn.execute("UPDATE children SET grade=? WHERE id=? AND grade=''", (src["grade"], cid))
    return cid


def _names(conn: sqlite3.Connection, user_id: int, child_ids: list[int]) -> list[str]:
    names = []
    for cid in child_ids:
        row = conn.execute("SELECT name FROM children WHERE id=? AND user_id=?", (cid, user_id)).fetchone()
        if row is None:
            raise LessonError("Дитину не знайдено в цьому журналі")
        if row["name"] not in names:
            names.append(row["name"])
    return names


def weekly(start: datetime, until: date | None) -> list[datetime]:
    """The starts of a lesson repeated weekly up to `until` (None — once)."""
    start = start.astimezone(KYIV)
    days = [start.date()]
    while until is not None and len(days) < MAX_WEEKS and days[-1] + timedelta(days=7) <= until:
        days.append(days[-1] + timedelta(days=7))
    return [_at(d, start) for d in days]


def _at(day: date, clock: datetime) -> datetime:
    """`day` at the wall-clock time of `clock`: it stays the same across the change to/from summer time."""
    return datetime(day.year, day.month, day.day, clock.hour, clock.minute, tzinfo=KYIV)


def add_lessons(conn: sqlite3.Connection, user_id: int, child_ids: list[int], new_names: list[str],
                start: datetime, minutes: int, until: date | None, created_by: str) -> list[str]:
    """Adds a lesson (or a weekly one up to `until`) to `user_id`'s journal. Returns the new event ids."""
    if not 15 <= minutes <= MAX_MINUTES:
        raise LessonError("Тривалість — від 15 хвилин до 6 годин")
    new_names = [n.strip() for n in new_names if n.strip()]
    check_names(new_names)
    names = _names(conn, user_id, child_ids)
    for n in new_names:
        names.append(conn.execute("SELECT name FROM children WHERE id=?",
                                  (find_or_create_child(conn, user_id, n),)).fetchone()["name"])
    names = list(dict.fromkeys(names))
    if not names:
        raise LessonError("Виберіть хоча б одну дитину")
    title = title_for(names)
    if len(title) > 280:
        raise LessonError("Забагато дітей для одного уроку")
    ensure_title(conn, user_id, title)
    if until is not None and until < start.astimezone(KYIV).date():
        raise LessonError("Дата «до» раніша за перший урок")
    starts = weekly(start, until)
    series = secrets.token_hex(6) if len(starts) > 1 else None
    ids = []
    for local in starts:
        eid = "m:" + secrets.token_hex(8)
        conn.execute(
            """INSERT INTO events(user_id, event_id, title, start_utc, end_utc, source, series, created_by)
               VALUES (?,?,?,?,?, 'manual', ?, ?)""",
            (user_id, eid, title, _utc(local), _utc(local + timedelta(minutes=minutes)), series, created_by))
        ids.append(eid)
    return ids


def _event(conn: sqlite3.Connection, user_id: int, event_id: str) -> sqlite3.Row:
    e = conn.execute("SELECT * FROM events WHERE user_id=? AND event_id=? AND removed=0",
                     (user_id, event_id)).fetchone()
    if e is None:
        raise LessonError("Урок не знайдено")
    return e


def _marked(conn: sqlite3.Connection, user_id: int, event_id: str) -> bool:
    r = conn.execute("SELECT status FROM marks WHERE user_id=? AND event_id=?", (user_id, event_id)).fetchone()
    return bool(r and r["status"])


def delete_lesson(conn: sqlite3.Connection, user_id: int, event_id: str, following: bool = False) -> int:
    """Deletes a manual lesson (and, with `following`, the later ones of its weekly series). Marked lessons stay:
    their pay was already counted. Returns how many were deleted."""
    e = _event(conn, user_id, event_id)
    if e["source"] != "manual":
        raise LessonError("Видалити можна лише урок, доданий у журналі; урок з календаря змінюють у календарі")
    rows = [e]
    if following and e["series"]:
        rows = conn.execute("""SELECT * FROM events WHERE user_id=? AND series=? AND start_utc>=? AND removed=0""",
                            (user_id, e["series"], e["start_utc"])).fetchall()
    n = 0
    for r in rows:
        if _marked(conn, user_id, r["event_id"]):
            if r["event_id"] == event_id:
                raise LessonError("Урок уже позначено — спершу зніміть позначку")
            continue
        conn.execute("UPDATE events SET removed=1 WHERE user_id=? AND event_id=?", (user_id, r["event_id"]))
        n += 1
    return n


def moved_times(conn: sqlite3.Connection, user_id: int, event_id: str, start: datetime,
                following: bool = False) -> list[tuple[str, datetime]]:
    """(event_id, new start) for a manual lesson moved to `start`. With `following` the later lessons of its weekly
    series move by as many days and get the same time; marked ones and ones handed to another teacher stay."""
    e = _event(conn, user_id, event_id)
    if e["source"] != "manual":
        raise LessonError("Перенести можна лише урок, доданий у журналі; урок з календаря переносять у календарі")
    if _marked(conn, user_id, event_id):
        raise LessonError("Урок уже позначено — спершу зніміть позначку")
    start = start.astimezone(KYIV)
    out = [(event_id, start)]
    if following and e["series"]:
        shift = start.date() - _local(e["start_utc"]).date()
        for r in conn.execute("""SELECT event_id, start_utc FROM events WHERE user_id=? AND series=? AND start_utc>?
                                 AND removed=0 ORDER BY start_utc""", (user_id, e["series"], e["start_utc"])).fetchall():
            if not _marked(conn, user_id, r["event_id"]):
                out.append((r["event_id"], _at(_local(r["start_utc"]).date() + shift, start)))
    return out


def reschedule(conn: sqlite3.Connection, user_id: int, event_id: str, start: datetime, minutes: int,
               following: bool = False) -> list[tuple[str, datetime]]:
    """Moves a manual lesson (see `moved_times`). Returns the moved lessons with their new starts."""
    if not 15 <= minutes <= MAX_MINUTES:
        raise LessonError("Тривалість — від 15 хвилин до 6 годин")
    times = moved_times(conn, user_id, event_id, start, following)
    for eid, s in times:
        conn.execute("UPDATE events SET start_utc=?, end_utc=? WHERE user_id=? AND event_id=?",
                     (_utc(s), _utc(s + timedelta(minutes=minutes)), user_id, eid))
    return times


def clashes(conn: sqlite3.Connection, user: sqlite3.Row, starts: list[datetime], minutes: int,
            ignore: set[str] = frozenset()) -> list[Lesson]:
    """The teacher's lessons that overlap any of the new times. Cancelled lessons and the lessons being moved
    themselves (`ignore`) take no time; lessons back to back do not overlap."""
    if not starts:
        return []
    slots = [(s, s + timedelta(minutes=minutes)) for s in starts]
    lessons = load_lessons(conn, user, min(starts).date() - timedelta(days=1), max(starts).date() + timedelta(days=2))
    return [l for l in lessons if l.event_id not in ignore and l.status != "cancelled"
            and any(l.start < b and a < l.end for a, b in slots)]


def clash_text(found: list[Lesson]) -> str:
    """«Накладка: 16.12 о 16:00 — Остап; …» or '' when there is none."""
    if not found:
        return ""
    rest = len(found) - 3
    return ("Накладка: " + "; ".join(f"{l.start:%d.%m} о {l.start:%H:%M} — {l.display_title}" for l in found[:3])
            + (f" і ще {rest}" if rest > 0 else ""))


def _members(conn: sqlite3.Connection, user_id: int, title: str) -> list[sqlite3.Row]:
    """The children of a title in `user_id`'s journal (through aliases, like load_lessons)."""
    from .ledger import canonical_title_id
    t = conn.execute("SELECT id FROM titles WHERE user_id=? AND title_key=?", (user_id, normalize(title))).fetchone()
    if t is None:
        tid = ensure_title(conn, user_id, title)
    else:
        tid = canonical_title_id(conn, t["id"])
    return conn.execute(
        """SELECT c.* FROM title_members tm JOIN children c ON c.id=tm.child_id
           WHERE tm.title_id=? ORDER BY tm.position, c.id""", (tid,)).fetchall()


def _check_no_transfer(conn: sqlite3.Connection, user_id: int, event_id: str) -> None:
    """A lesson given back to a teacher whose child is being handed over would go again at the next sync
    (`apply_transfers`) — say so instead of letting it bounce."""
    orig = conn.execute("SELECT title, start_utc FROM events WHERE user_id=? AND event_id=?",
                        (user_id, event_id)).fetchone()
    if orig is None:
        return
    kids = [m["id"] for m in _members(conn, user_id, orig["title"])]
    if len(kids) != 1:
        return                                  # group lessons are never handed over by a transfer
    t = conn.execute("""SELECT t.since, c.name FROM transfers t JOIN children c ON c.id=t.child_id
                        WHERE t.from_user=? AND t.child_id=?""", (user_id, kids[0])).fetchone()
    if t is not None:
        since = date.fromisoformat(t["since"])
        if orig["start_utc"] >= _utc(datetime(since.year, since.month, since.day, tzinfo=KYIV)):
            raise LessonError(f"Учня «{t['name']}» передано з {since:%d.%m} — цей урок перейшов би знову. "
                              "Щоб лишити його тут, спершу зупиніть передачу на сторінці учня.")


def move_lesson(conn: sqlite3.Connection, from_user: int, event_id: str, to_user: int, by: str) -> str:
    """Hands one unmarked lesson to another teacher. Returns the copy's event id."""
    if from_user == to_user:
        raise LessonError("Це той самий вчитель")
    if conn.execute("SELECT 1 FROM users WHERE id=?", (to_user,)).fetchone() is None:
        raise LessonError("Вчителя не знайдено")
    e = _event(conn, from_user, event_id)
    if _marked(conn, from_user, event_id):
        raise LessonError("Урок уже позначено — передати можна лише непозначений")
    # a lesson handed on again keeps pointing at the original (a calendar or manual lesson)
    origin_user, origin_event = (e["origin_user"], e["origin_event"]) if e["source"] == "moved" else (from_user, event_id)
    if e["source"] == "moved" and origin_user == to_user:   # back to where it came from
        _check_no_transfer(conn, origin_user, origin_event)
        conn.execute("DELETE FROM events WHERE user_id=? AND event_id=?", (from_user, event_id))
        conn.execute("UPDATE events SET removed=0 WHERE user_id=? AND event_id=?", (origin_user, origin_event))
        return origin_event
    kids = [child_like(conn, to_user, m) for m in _members(conn, from_user, e["title"])]
    if not kids:
        raise LessonError("У назві уроку немає дітей")
    title = title_for(_names(conn, to_user, kids))
    if is_trial(e["title"]):
        title = "Пробне: " + title
    ensure_title(conn, to_user, title)
    if e["source"] == "moved":
        conn.execute("DELETE FROM events WHERE user_id=? AND event_id=?", (from_user, event_id))
    else:
        conn.execute("UPDATE events SET removed=2 WHERE user_id=? AND event_id=?", (from_user, event_id))
    new_id = f"mv:{origin_user}:{origin_event}"[:200]
    conn.execute(
        """INSERT INTO events(user_id, event_id, title, start_utc, end_utc, meet_url, board_url, location, removed,
                              source, origin_user, origin_event, created_by)
           VALUES (?,?,?,?,?,?,?,?,0,'moved',?,?,?)
           ON CONFLICT(user_id, event_id) DO UPDATE SET title=excluded.title, start_utc=excluded.start_utc,
             end_utc=excluded.end_utc, removed=0, created_by=excluded.created_by""",
        (to_user, new_id, title, e["start_utc"], e["end_utc"], e["meet_url"], e["board_url"], e["location"],
         origin_user, origin_event, by))
    return new_id


def return_lesson(conn: sqlite3.Connection, user_id: int, event_id: str, by: str) -> str:
    """Gives a handed-over lesson back to the teacher it came from."""
    e = _event(conn, user_id, event_id)
    if e["source"] != "moved":
        raise LessonError("Цей урок не передавали")
    return move_lesson(conn, user_id, event_id, e["origin_user"], by)


def follow_calendar(conn: sqlite3.Connection, user_id: int) -> None:
    """After a calendar sync of `user_id`: copies of their handed-over lessons follow the original's time and links;
    a copy whose original left the calendar goes too (unless it is already marked)."""
    for e in conn.execute(
            """SELECT * FROM events e WHERE user_id=? AND source='calendar' AND removed IN (1, 2) AND EXISTS (
                 SELECT 1 FROM events c WHERE c.source='moved' AND c.origin_user=e.user_id
                   AND c.origin_event=e.event_id AND c.removed=0)""", (user_id,)).fetchall():
        for c in conn.execute("SELECT * FROM events WHERE source='moved' AND origin_user=? AND origin_event=?",
                              (user_id, e["event_id"])).fetchall():
            if e["removed"] == 2:
                if (c["start_utc"], c["end_utc"], c["meet_url"], c["board_url"], c["location"]) != (
                        e["start_utc"], e["end_utc"], e["meet_url"], e["board_url"], e["location"]):
                    conn.execute("""UPDATE events SET start_utc=?, end_utc=?, meet_url=?, board_url=?, location=?
                                    WHERE user_id=? AND event_id=?""",
                                 (e["start_utc"], e["end_utc"], e["meet_url"], e["board_url"], e["location"],
                                  c["user_id"], c["event_id"]))
            elif c["removed"] == 0 and not _marked(conn, c["user_id"], c["event_id"]):
                conn.execute("UPDATE events SET removed=1 WHERE user_id=? AND event_id=?", (c["user_id"], c["event_id"]))


def _solo_lessons(conn: sqlite3.Connection, user_id: int, child_id: int, since: date) -> tuple[list[str], int]:
    """Unmarked lessons of `user_id` from `since` where `child_id` is the only child; and how many group lessons
    with that child there are (they are not handed over)."""
    since_utc = _utc(datetime(since.year, since.month, since.day, tzinfo=KYIV))
    solo, groups, members = [], 0, {}
    for e in conn.execute("""SELECT event_id, title FROM events WHERE user_id=? AND removed=0 AND start_utc>=?
                             AND source<>'moved' ORDER BY start_utc""", (user_id, since_utc)).fetchall():
        if e["title"] not in members:
            members[e["title"]] = [m["id"] for m in _members(conn, user_id, e["title"])]
        ids = members[e["title"]]
        if child_id not in ids or _marked(conn, user_id, e["event_id"]):
            continue
        if ids == [child_id]:
            solo.append(e["event_id"])
        else:
            groups += 1
    return solo, groups


def transfer_child(conn: sqlite3.Connection, from_user: int, child_id: int, to_user: int, since: date,
                   by: str) -> dict:
    """Hands a child over to another teacher from `since` on (see the module docstring)."""
    if from_user == to_user:
        raise LessonError("Це той самий вчитель")
    if conn.execute("SELECT 1 FROM users WHERE id=?", (to_user,)).fetchone() is None:
        raise LessonError("Вчителя не знайдено")
    src = conn.execute("SELECT * FROM children WHERE id=? AND user_id=?", (child_id, from_user)).fetchone()
    if src is None:
        raise LessonError("Дитину не знайдено")
    if not src["student_id"] and src["full_name"]:
        school.link(conn, child_id, create=True)
        src = conn.execute("SELECT * FROM children WHERE id=?", (child_id,)).fetchone()
    new_child = child_like(conn, to_user, src)
    conn.execute("DELETE FROM transfers WHERE from_user=? AND child_id=?", (from_user, child_id))
    # handing the child back: the transfer the other way stops and its lessons from `since` on go back
    returned = 0
    back = conn.execute("SELECT id FROM transfers WHERE from_user=? AND child_id=? AND to_user=?",
                        (to_user, new_child, from_user)).fetchone()
    if back is not None:
        conn.execute("DELETE FROM transfers WHERE id=?", (back["id"],))
        since_utc = _utc(datetime(since.year, since.month, since.day, tzinfo=KYIV))
        for c in conn.execute("""SELECT event_id, title FROM events WHERE user_id=? AND source='moved'
                                 AND origin_user=? AND removed=0 AND start_utc>=?""",
                              (from_user, to_user, since_utc)).fetchall():
            if ([m["id"] for m in _members(conn, from_user, c["title"])] == [child_id]
                    and not _marked(conn, from_user, c["event_id"])):
                move_lesson(conn, from_user, c["event_id"], to_user, by)
                returned += 1
    conn.execute("INSERT INTO transfers(from_user, child_id, to_user, since, created_by) VALUES (?,?,?,?,?)",
                 (from_user, child_id, to_user, since.isoformat(), by))
    solo, groups = _solo_lessons(conn, from_user, child_id, since)
    for eid in solo:
        move_lesson(conn, from_user, eid, to_user, by)
    return {"moved": len(solo) + returned, "groups": groups, "child_id": new_child}


def cancel_transfer(conn: sqlite3.Connection, from_user: int, child_id: int) -> None:
    """Stops handing the child's new calendar lessons over; lessons already handed over stay where they are."""
    conn.execute("DELETE FROM transfers WHERE from_user=? AND child_id=?", (from_user, child_id))


def apply_transfers(conn: sqlite3.Connection, user_id: int) -> int:
    """After a calendar sync: lessons the calendar added for handed-over children go to their new teachers."""
    n = 0
    for t in conn.execute("SELECT * FROM transfers WHERE from_user=?", (user_id,)).fetchall():
        solo, _ = _solo_lessons(conn, user_id, t["child_id"], date.fromisoformat(t["since"]))
        for eid in solo:
            move_lesson(conn, user_id, eid, t["to_user"], t["created_by"] or "")
            n += 1
    return n


def transfer_of(conn: sqlite3.Connection, user_id: int, child_id: int) -> sqlite3.Row | None:
    return conn.execute(
        """SELECT t.*, u.name AS to_name, u.email AS to_email FROM transfers t JOIN users u ON u.id=t.to_user
           WHERE t.from_user=? AND t.child_id=?""", (user_id, child_id)).fetchone()
