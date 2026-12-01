"""Matching calendar children to rows (full names) of the linked Google Sheet.

In the calendar children appear as «Аня Демченко 11 клас», «Макар», «Остапчук Поліна», and in the sheet as
«Демченко Анна Петрівна». The list of full names comes from the sheet (month tab + «Дані про учнів»),
and the most likely row is picked by surname, first name (including diminutives) and grade.
"""
from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass
from datetime import date

from .google import GoogleClient
from .sheets import find_month_tab, quote_tab
from . import school
from .titles import grade_from, normalize

# Diminutive and colloquial forms → full first name (in the normalised form, see _key)
DIMINUTIVES = {
    "аня": "анна", "анюта": "анна", "ганна": "анна", "аннa": "анна",
    "іра": "ірина", "ірочка": "ірина", "ірка": "ірина",
    "даша": "дарія", "дарья": "дарія", "дар'я": "дарія",
    "маша": "марія", "марійка": "марія", "мария": "марія",
    "катя": "катерина", "екатерина": "катерина",
    "настя": "анастасія", "анастасия": "анастасія",
    "ліза": "єлизавета", "лиза": "єлизавета", "елизавета": "єлизавета", "єлізавета": "єлизавета",
    "соня": "софія", "софия": "софія", "софійка": "софія",
    "саша": "олександр", "сашко": "олександр", "александр": "олександр",
    "женя": "євген", "евгений": "євген", "євгеній": "євген",
    "діма": "дмитро", "дима": "дмитро", "дмитрий": "дмитро",
    "вова": "володимир", "владимир": "володимир",
    "влад": "владислав", "владік": "владислав",
    "юля": "юлія", "юлия": "юлія",
    "оля": "ольга", "олечка": "ольга",
    "таня": "тетяна", "татьяна": "тетяна",
    "наташа": "наталія", "наталья": "наталія", "наталя": "наталія",
    "віка": "вікторія", "вика": "вікторія", "виктория": "вікторія",
    "ксюша": "ксенія", "ксения": "ксенія",
    "поля": "поліна", "полина": "поліна",
    "ваня": "іван", "иван": "іван",
    "макс": "максим",
    "миша": "михайло", "михаил": "михайло",
    "коля": "микола", "николай": "микола",
    "сергей": "сергій", "андрей": "андрій", "алексей": "олексій", "льоша": "олексій", "леша": "олексій",
    "ілля": "ілля", "илья": "ілля",
    "давид": "давід",
    "кирилл": "кирило", "тимофей": "тимофій", "артем": "артем", "артём": "артем",
    "мілана": "мілана", "милана": "мілана", "кира": "кіра",
    "карина": "каріна", "алина": "аліна", "диана": "діана", "валерия": "валерія", "лера": "валерія",
}
STOP_WORDS = {"клас", "кл", "нмт", "зно", "онлайн", "очно", "пара", "група", "групa", "інд", "індив", "пробне",
              "пробний", "урок", "математика", "алгебра", "геометрія"}


def _key(word: str) -> str:
    """A word for comparison: lower case, no apostrophes, и/і and е/є/ё folded."""
    w = normalize(word).replace("'", "")
    w = w.translate(str.maketrans({"и": "і", "ї": "і", "ы": "і", "є": "е", "ё": "е", "э": "е", "ґ": "г"}))
    return w


def _first_name(word: str) -> str:
    w = normalize(word).replace("'", "")
    return _key(DIMINUTIVES.get(w, w))


def name_tokens(text: str) -> list[str]:
    words = re.findall(r"[^\W\d_]+(?:['’][^\W\d_]+)?", text)
    return [w for w in words if normalize(w) not in STOP_WORDS and len(w) > 1]


@dataclass(frozen=True)
class RosterEntry:
    pib: str
    grade: str = ""

    @property
    def surname(self) -> str:
        t = name_tokens(self.pib)
        return _key(t[0]) if t else ""

    @property
    def first(self) -> str:
        t = name_tokens(self.pib)
        return _first_name(t[1]) if len(t) > 1 else ""


@dataclass
class Suggestion:
    entry: RosterEntry | None
    score: int
    confident: bool
    candidates: list[RosterEntry]


def score(child_name: str, child_grade: str, entry: RosterEntry) -> int:
    tokens = name_tokens(child_name)
    keys = {_key(t) for t in tokens}
    firsts = {_first_name(t) for t in tokens}
    s = 0
    surname_hit = bool(entry.surname) and entry.surname in keys
    first_hit = bool(entry.first) and entry.first in firsts
    if surname_hit:
        s += 3
    if first_hit:
        s += 2
    if not (surname_hit or first_hit):
        return 0
    grade = child_grade or grade_from(child_name)
    if grade and entry.grade:
        s += 1 if grade == entry.grade else -1
    return max(s, 1)


def suggest(child_name: str, child_grade: str, roster: list[RosterEntry]) -> Suggestion:
    scored = sorted(((score(child_name, child_grade, e), e) for e in roster), key=lambda x: -x[0])
    scored = [(s, e) for s, e in scored if s > 0]
    if not scored:
        return Suggestion(None, 0, False, [])
    best_score, best = scored[0]
    runner = scored[1][0] if len(scored) > 1 else 0
    # Confident: there is a surname, or first name + grade, or the first name is unique in the sheet.
    # Long titles («Основи програмування (Лаб)… Петренко Олег Іванович») are not children — only a suggestion.
    short = len(name_tokens(child_name)) <= 3
    confident = short and best_score >= 2 and best_score > runner and (best_score >= 3 or len(scored) == 1)
    return Suggestion(best, best_score, confident, [e for _s, e in scored[:5]])


# --- Full names from the sheet ---------------------------------------------------------------

def _clean_pib(value) -> str:
    return " ".join(str(value).split()) if value is not None else ""


def _grade_text(value) -> str:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return str(int(value)) if float(value).is_integer() else str(value)
    m = re.search(r"\d{1,2}", str(value or ""))
    return m.group(0) if m else ""


def read_roster(client: GoogleClient, spreadsheet_id: str, today: date) -> list[RosterEntry]:
    """Full name and grade from the current month tab (columns A, B) and from «Дані про учнів» (column A)."""
    tab, tabs = find_month_tab(client, spreadsheet_id, today.year, today.month)
    ranges = []
    if tab is not None:
        ranges.append(f"{quote_tab(tab['title'])}!A1:B400")
    info = next((t for t in tabs if normalize(t["title"]).startswith("дані про учн")), None)
    if info is not None:
        ranges.append(f"{quote_tab(info['title'])}!A1:B400")
    if not ranges:
        return []
    data = client.values_batch_get(spreadsheet_id, ranges)
    entries: dict[str, RosterEntry] = {}
    for vr in data.get("valueRanges", []):
        for row in vr.get("values", []) or []:
            pib = _clean_pib(row[0] if row else "")
            low = normalize(pib)
            if not pib or low in ("піб", "пiб") or low.startswith(("пробн", "разом", "всього")):
                continue
            if len(name_tokens(pib)) < 2:      # «Листопад», «Денис» without a surname — not a full name
                continue
            grade = _grade_text(row[1]) if len(row) > 1 else ""
            key = normalize(pib)
            if key not in entries or (grade and not entries[key].grade):
                entries[key] = RosterEntry(pib, grade)
    return sorted(entries.values(), key=lambda e: e.pib.casefold())


def save_roster(conn: sqlite3.Connection, user_id: int, roster: list[RosterEntry]) -> None:
    conn.execute("DELETE FROM sheet_roster WHERE user_id=?", (user_id,))
    conn.executemany("INSERT INTO sheet_roster(user_id, pib, grade) VALUES (?,?,?)",
                     [(user_id, e.pib, e.grade) for e in roster])


def load_roster(conn: sqlite3.Connection, user_id: int) -> list[RosterEntry]:
    return [RosterEntry(r["pib"], r["grade"]) for r in conn.execute(
        "SELECT pib, grade FROM sheet_roster WHERE user_id=? ORDER BY pib COLLATE NOCASE", (user_id,))]


def apply_confident(conn: sqlite3.Connection, user_id: int, roster: list[RosterEntry]) -> list[tuple[str, str]]:
    """Fills in a confidently matched sheet row for children without a full name. Returns [(name, full name)]."""
    done = []
    for ch in conn.execute(
        """SELECT c.* FROM children c WHERE c.user_id=? AND c.full_name='' AND EXISTS
           (SELECT 1 FROM title_members tm JOIN titles t ON t.id=tm.title_id WHERE tm.child_id=c.id AND t.hidden=0)""",
        (user_id,),
    ).fetchall():
        s = suggest(ch["name"], ch["grade"], roster)
        if s.entry and s.confident:
            conn.execute("UPDATE children SET full_name=?, grade=CASE WHEN grade='' THEN ? ELSE grade END, "
                         "pib_auto=1 WHERE id=?", (s.entry.pib, s.entry.grade, ch["id"]))
            school.link(conn, ch["id"])     # the same full name elsewhere in the school is the same student
            done.append((ch["name"], s.entry.pib))
    return done
