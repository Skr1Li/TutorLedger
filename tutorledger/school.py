"""The school's students: one record per child for the whole school, with its own id.

A teacher's `children` row is how that teacher's calendar names the child («Аня 11 клас»); `children.student_id`
links it to the school student. The shared profile (full name, grade, school, parents) lives in `students` and is
copied into every linked `children` row, so the sheet sync, stats and pages keep reading `children` as before.
Level, goals and trial status stay per teacher: they depend on the subject.

A child gets linked when it gets a full name (by hand or matched from the sheet: the same normalized full name
anywhere in the school is the same student), when a teacher picks a student from the school list, or when a
teacher adds a new child. Calendar fragments that never get a full name stay unlinked and out of the list.
Duplicates created by two teachers are merged by the admin (`merge`).
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field

from . import contacts
from .titles import normalize

SHARED = ("full_name", "grade", "school", "contacts")    # contacts: JSON list (contacts.py)


def _empty(value) -> bool:
    return not value or value == "[]"


def _student(conn: sqlite3.Connection, student_id: int | None) -> sqlite3.Row | None:
    """The student, following merges to the one that was kept."""
    seen = set()
    while student_id and student_id not in seen:
        seen.add(student_id)
        row = conn.execute("SELECT * FROM students WHERE id=?", (student_id,)).fetchone()
        if row is None or not row["merged_into"]:
            return row
        student_id = row["merged_into"]
    return None


def resolve(conn: sqlite3.Connection, student_id: int) -> int | None:
    row = _student(conn, student_id)
    return row["id"] if row else None


def find_by_pib(conn: sqlite3.Connection, full_name: str) -> sqlite3.Row | None:
    key = normalize(full_name)
    if not key:
        return None
    for r in conn.execute("SELECT * FROM students WHERE merged_into IS NULL AND full_name<>''"):
        if normalize(r["full_name"]) == key:
            return r
    return None


def pull(conn: sqlite3.Connection, student_id: int) -> None:
    """Copies the student's shared profile into every linked teacher's child."""
    s = conn.execute("SELECT * FROM students WHERE id=?", (student_id,)).fetchone()
    conn.execute(f"UPDATE children SET {', '.join(f'{f}=?' for f in SHARED)} WHERE student_id=?",
                 (*[s[f] for f in SHARED], student_id))


def _fill_from_child(conn: sqlite3.Connection, student_id: int, ch: sqlite3.Row) -> None:
    """Fields the student does not have yet are taken from the child (nothing is overwritten)."""
    s = conn.execute("SELECT * FROM students WHERE id=?", (student_id,)).fetchone()
    for f in SHARED:
        if _empty(s[f]) and not _empty(ch[f]):
            conn.execute(f"UPDATE students SET {f}=? WHERE id=?", (ch[f], student_id))
    if not s["name"] and ch["name"]:
        conn.execute("UPDATE students SET name=? WHERE id=?", (ch["name"], student_id))


def _create_from_child(conn: sqlite3.Connection, ch: sqlite3.Row, created_by: int | None) -> int:
    return conn.execute(
        f"INSERT INTO students(name, {', '.join(SHARED)}, created_by) VALUES (?,{','.join('?' * len(SHARED))},?)",
        (ch["name"], *[ch[f] for f in SHARED], created_by)).lastrowid


def attach(conn: sqlite3.Connection, child_id: int, student_id: int) -> None:
    ch = conn.execute("SELECT * FROM children WHERE id=?", (child_id,)).fetchone()
    _fill_from_child(conn, student_id, ch)
    conn.execute("UPDATE children SET student_id=? WHERE id=?", (student_id, child_id))
    pull(conn, student_id)


def link(conn: sqlite3.Connection, child_id: int, *, create: bool = False, created_by: int | None = None) -> int | None:
    """Links the child to the school student with the same full name (creating one if needed). Without a full
    name the child is linked only with create=True — a teacher added it on purpose, not a calendar fragment."""
    ch = conn.execute("SELECT * FROM children WHERE id=?", (child_id,)).fetchone()
    if ch is None:
        return None
    if ch["student_id"]:
        return resolve(conn, ch["student_id"])
    if not ch["full_name"] and not create:
        return None
    found = find_by_pib(conn, ch["full_name"]) if ch["full_name"] else None
    student_id = found["id"] if found else _create_from_child(conn, ch, created_by or ch["user_id"])
    attach(conn, child_id, student_id)
    return student_id


def update_child(conn: sqlite3.Connection, child_id: int, fields: dict[str, str], **extra) -> None:
    """Saves a child's fields. Shared ones go to the school student and to every teacher's copy.
    A new full name for a student that other teachers also have means another child — this one is relinked
    instead of renaming the student for everybody. `extra` — more child columns (e.g. pib_auto)."""
    ch = conn.execute("SELECT * FROM children WHERE id=?", (child_id,)).fetchone()
    own = {k: v for k, v in fields.items() if k not in SHARED}
    own.update(extra)
    if own:
        conn.execute(f"UPDATE children SET {', '.join(f'{k}=?' for k in own)} WHERE id=?", (*own.values(), child_id))
    shared = {k: v for k, v in fields.items() if k in SHARED}
    if not shared:
        return
    sid = resolve(conn, ch["student_id"]) if ch["student_id"] else None
    if sid and "full_name" in shared:
        st = conn.execute("SELECT * FROM students WHERE id=?", (sid,)).fetchone()
        others = conn.execute("SELECT COUNT(*) FROM children WHERE student_id=? AND id<>?", (sid, child_id)).fetchone()[0]
        if st["full_name"] and normalize(shared["full_name"]) != normalize(st["full_name"]) and others:
            # Another child: this copy's grade, school and contacts came from the other child's profile —
            # keeping them would give this child someone else's parents' phones (and pass them on to its student).
            blank = {f: ("[]" if f == "contacts" else "") for f in SHARED if f not in shared}
            conn.execute(f"UPDATE children SET student_id=NULL, {', '.join(f'{f}=?' for f in blank)} WHERE id=?",
                         (*blank.values(), child_id))
            sid = None
    if sid:
        conn.execute(f"UPDATE students SET {', '.join(f'{k}=?' for k in shared)} WHERE id=?", (*shared.values(), sid))
        pull(conn, sid)
    else:
        conn.execute(f"UPDATE children SET {', '.join(f'{k}=?' for k in shared)} WHERE id=?",
                     (*shared.values(), child_id))
        link(conn, child_id)


def add_contacts(conn: sqlite3.Connection, student_id: int, items: list[dict]) -> None:
    """Adds contacts the student does not have yet (and copies them to every teacher's child)."""
    student_id = resolve(conn, student_id)
    if not student_id:
        return
    s = conn.execute("SELECT contacts FROM students WHERE id=?", (student_id,)).fetchone()
    conn.execute("UPDATE students SET contacts=? WHERE id=?",
                 (contacts.dumps(contacts.union(contacts.load(s["contacts"]), items)), student_id))
    pull(conn, student_id)


def child_for(conn: sqlite3.Connection, user_id: int, student_id: int) -> int:
    """This teacher's child for a school student; created (linked) if the teacher has none yet."""
    student_id = resolve(conn, student_id)
    row = conn.execute("SELECT id FROM children WHERE user_id=? AND student_id=?", (user_id, student_id)).fetchone()
    if row:
        return row["id"]
    s = conn.execute("SELECT * FROM students WHERE id=?", (student_id,)).fetchone()
    name = s["name"] or s["full_name"]
    cid = conn.execute("INSERT INTO children(user_id, name, student_id) VALUES (?,?,?)",
                       (user_id, name, student_id)).lastrowid
    pull(conn, student_id)
    return cid


def merge(conn: sqlite3.Connection, keep_id: int, drop_id: int) -> None:
    """The admin found that two students are one child: `drop` joins `keep`. Its empty fields are filled from
    `drop`, contacts are joined, every teacher's child points to `keep`, and a teacher who had both gets them
    merged into one."""
    from .ledger import merge_children

    keep_id, drop_id = resolve(conn, keep_id), resolve(conn, drop_id)
    if not keep_id or not drop_id or keep_id == drop_id:
        return
    keep = conn.execute("SELECT * FROM students WHERE id=?", (keep_id,)).fetchone()
    drop = conn.execute("SELECT * FROM students WHERE id=?", (drop_id,)).fetchone()
    for f in (*SHARED, "name"):
        if _empty(keep[f]) and not _empty(drop[f]):
            conn.execute(f"UPDATE students SET {f}=? WHERE id=?", (drop[f], keep_id))
    both = contacts.union(contacts.load(keep["contacts"]), contacts.load(drop["contacts"]))
    conn.execute("UPDATE students SET contacts=? WHERE id=?", (contacts.dumps(both), keep_id))
    conn.execute("UPDATE children SET student_id=? WHERE student_id=?", (keep_id, drop_id))
    conn.execute("UPDATE students SET merged_into=? WHERE id=? OR merged_into=?", (keep_id, drop_id, drop_id))
    for r in conn.execute("""SELECT user_id, GROUP_CONCAT(id) AS ids FROM children WHERE student_id=?
                             GROUP BY user_id HAVING COUNT(*) > 1""", (keep_id,)).fetchall():
        ids = sorted(int(x) for x in r["ids"].split(","))
        for cid in ids[1:]:
            merge_children(conn, r["user_id"], cid, ids[0])
    pull(conn, keep_id)


# --- Lists ----------------------------------------------------------------------------------

@dataclass
class Entry:
    id: int
    name: str
    full_name: str
    grade: str
    teachers: list[str] = field(default_factory=list)      # «Математика · Марина»
    teacher_ids: set[int] = field(default_factory=set)
    calendar_names: list[str] = field(default_factory=list)  # how each teacher's calendar names the child
    created_at: str = ""

    @property
    def label(self) -> str:
        return self.full_name or self.name


def registry(conn: sqlite3.Connection) -> list[Entry]:
    """All school students (not merged away) with who teaches them."""
    users = {r["id"]: r["name"] or r["email"] for r in conn.execute("SELECT id, name, email FROM users")}
    main = {}
    for r in conn.execute("""SELECT ts.user_id, s.name FROM teacher_subjects ts JOIN subjects s ON s.id=ts.subject_id
                             ORDER BY ts.position DESC"""):
        main[r["user_id"]] = r["name"]          # position 0 comes last and wins
    entries = {r["id"]: Entry(r["id"], r["name"], r["full_name"], r["grade"], created_at=r["created_at"])
               for r in conn.execute("SELECT * FROM students WHERE merged_into IS NULL")}
    for r in conn.execute("SELECT user_id, student_id, name FROM children WHERE student_id IS NOT NULL ORDER BY id"):
        e = entries.get(r["student_id"])
        if e is None:
            continue
        if r["user_id"] not in e.teacher_ids:
            e.teacher_ids.add(r["user_id"])
            e.teachers.append(" · ".join(x for x in (main.get(r["user_id"], ""), users.get(r["user_id"], "")) if x))
        e.calendar_names.append(f"{users.get(r['user_id'], '')}: «{r['name']}»")
    return sorted(entries.values(), key=lambda e: e.label.casefold())


def other_teachers(conn: sqlite3.Connection, student_id: int | None, user_id: int) -> list[str]:
    """Who else teaches this student and what: «Історія · Олег». Their lessons are not shown to this teacher."""
    if not student_id:
        return []
    out = []
    for r in conn.execute(
        """SELECT DISTINCT u.id, COALESCE(NULLIF(u.name, ''), u.email) AS who FROM children c JOIN users u ON u.id=c.user_id
           WHERE c.student_id=? AND c.user_id<>? ORDER BY who""", (student_id, user_id)):
        subjects = [s["name"] for s in conn.execute(
            """SELECT s.name FROM teacher_subjects ts JOIN subjects s ON s.id=ts.subject_id
               WHERE ts.user_id=? ORDER BY ts.position""", (r["id"],))]
        out.append(" · ".join([", ".join(subjects), r["who"]]) if subjects else r["who"])
    return out


def _person_key(e: Entry) -> str:
    """Surname + first name (without patronymic and notes like «БО»), or the short name with the grade."""
    words = normalize(e.full_name).split()
    if len(words) >= 2:
        return " ".join(words[:2])
    return f"{normalize(e.name)}|{e.grade}" if e.name else ""


def possible_duplicates(entries: list[Entry]) -> list[list[Entry]]:
    """Groups that look like one child — for the admin to check and merge. Only a hint: nothing is merged."""
    groups: dict[str, list[Entry]] = {}
    for e in entries:
        key = _person_key(e)
        if key:
            groups.setdefault(key, []).append(e)
    return [g for g in groups.values() if len(g) > 1]
