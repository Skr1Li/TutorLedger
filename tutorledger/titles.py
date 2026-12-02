"""Parsing event titles: «Давід, Поліна та Богдан», «Ірина (1,5 год)», «Анна 8 клас»."""
from __future__ import annotations

import re
from dataclasses import dataclass

_APOSTROPHES = str.maketrans({"’": "'", "ʼ": "'", "`": "'", "‘": "'"})
_SEPARATOR_WORDS = re.compile(r"\s+(?:та|і|й|и|and)\s+|\s*[,;&+]\s*", re.IGNORECASE)
_HOURS = re.compile(r"(\d+(?:[.,]\d+)?)\s*(?:год|г|h)\.?", re.IGNORECASE)
_TRIAL = re.compile(r"^\s*пробн\w*(?:\s+урок\w*)?\s*[:\-–—]?\s*", re.IGNORECASE)
# «(онлайн)», «(очно)» in a title is the lesson format, not part of the name
_FORMAT_WORDS = re.compile(r"^\s*(онлайн|online|очно|офлайн|offline|зум|zoom)\s*$", re.IGNORECASE)
_GRADE = re.compile(r"(\d{1,2})\s*(?:-?\s*(?:й|ий|ій))?\s*кл(?:ас|\.)?", re.IGNORECASE)


def grade_from(text: str) -> str:
    """«Аня 8 клас» → «8»."""
    m = _GRADE.search(text)
    return m.group(1) if m and 1 <= int(m.group(1)) <= 12 else ""


def format_from(text: str) -> str:
    """«Макар(онлайн)» → «online»."""
    for m in re.finditer(r"\(([^)]*)\)", text):
        w = m.group(1).strip().casefold()
        if w in ("онлайн", "online", "зум", "zoom"):
            return "online"
        if w in ("очно", "офлайн", "offline"):
            return "offline"
    return ""


@dataclass(frozen=True)
class Member:
    name: str
    hours: float | None = None


def normalize(text: str) -> str:
    """Key for comparing titles and full names: case-insensitive, no extra spaces, one kind of apostrophe."""
    return " ".join(text.translate(_APOSTROPHES).casefold().split())


def is_trial(title: str) -> bool:
    return bool(_TRIAL.match(title))


def _split_top_level(text: str) -> list[str]:
    """Splits on separators only outside brackets, because «(1,5 год)» contains a comma."""
    parts: list[str] = []
    depth = 0
    buf: list[str] = []
    protected = []  # positions inside brackets
    for ch in text:
        if ch == "(":
            depth += 1
        elif ch == ")" and depth:
            depth -= 1
        protected.append(depth > 0 or ch in "()")
        buf.append(ch)
    s = "".join(buf)
    start = 0
    for m in _SEPARATOR_WORDS.finditer(s):
        if any(protected[m.start():m.end()]):
            continue
        parts.append(s[start:m.start()])
        start = m.end()
    parts.append(s[start:])
    return [p.strip() for p in parts if p.strip()]


def _parse_member(part: str) -> Member:
    hours = None
    name = part
    for m in re.finditer(r"\(([^)]*)\)", part):
        hm = _HOURS.search(m.group(1))
        if hm:
            hours = float(hm.group(1).replace(",", "."))
            name = name.replace(m.group(0), " ")
        elif _FORMAT_WORDS.match(m.group(1)):
            name = name.replace(m.group(0), " ")
    name = " ".join(name.split()).strip(" -–—:")
    return Member(name=name, hours=hours)


MAX_TITLE = 300   # a title is a few names; anything longer is cut, so a huge one cannot slow every page down


def parse_title(title: str) -> list[Member]:
    title = title[:MAX_TITLE]
    text = _TRIAL.sub("", title, count=1).strip()
    if not text:
        return [Member(name=title.strip())]
    members = [_parse_member(p) for p in _split_top_level(text)]
    members = [m for m in members if m.name]
    if len(members) > 1:
        # «Пані Марія, день народження», «Олег, перенос»: a part starting lowercase is a note, not a child
        names = [m for m in members if not m.name[:1].islower()]
        if names:
            members = names
    return members or [Member(name=text)]
