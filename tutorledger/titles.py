"""Розбір назв подій: «Давід, Поліна та Богдан», «Ірина (1,5 год)», «Анна 8 клас»."""
from __future__ import annotations

import re
from dataclasses import dataclass

_APOSTROPHES = str.maketrans({"’": "'", "ʼ": "'", "`": "'", "‘": "'"})
_SEPARATOR_WORDS = re.compile(r"\s+(?:та|і|й|и|and)\s+|\s*[,;&+]\s*", re.IGNORECASE)
_HOURS = re.compile(r"(\d+(?:[.,]\d+)?)\s*(?:год|г|h)\.?", re.IGNORECASE)
_TRIAL = re.compile(r"^\s*пробн\w*(?:\s+урок\w*)?\s*[:\-–—]?\s*", re.IGNORECASE)


@dataclass(frozen=True)
class Member:
    name: str
    hours: float | None = None


def normalize(text: str) -> str:
    """Ключ для порівняння назв і ПІБ: без регістру, зайвих пробілів і різних апострофів."""
    return " ".join(text.translate(_APOSTROPHES).casefold().split())


def is_trial(title: str) -> bool:
    return bool(_TRIAL.match(title))


def _split_top_level(text: str) -> list[str]:
    """Ділить по роздільниках лише поза дужками, бо «(1,5 год)» містить кому."""
    parts: list[str] = []
    depth = 0
    buf: list[str] = []
    protected = []  # позиції всередині дужок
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
    name = " ".join(name.split()).strip(" -–—:")
    return Member(name=name, hours=hours)


def parse_title(title: str) -> list[Member]:
    text = _TRIAL.sub("", title, count=1).strip()
    if not text:
        return [Member(name=title.strip())]
    members = [_parse_member(p) for p in _split_top_level(text)]
    members = [m for m in members if m.name]
    return members or [Member(name=text)]
