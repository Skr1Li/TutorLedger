"""How to reach a student and their family: a phone call or a chat in a messenger.

A profile keeps a list of contacts (JSON in `contacts`, part of the school student's shared profile, see school.py):
who («Учень», «Мама», …), a name, a phone and one field per messenger or social network. Each field takes what people
usually have at hand — a number, «@nick» or a link — and `actions` turns it into buttons. Links are built only here
and only with the tel:, viber: and https: schemes: nothing a teacher typed becomes an href as it is.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from urllib.parse import parse_qs, quote, urlsplit

DEFAULT_CC = "380"        # the school's country: «050 123 45 67» is +380 50 123 45 67
FIELDS = ("who", "name", "phone", "viber", "telegram", "whatsapp", "signal", "instagram", "facebook", "other")
NETWORKS = ("viber", "telegram", "whatsapp", "signal", "instagram", "facebook", "other")
LABELS = {"viber": "Viber", "telegram": "Telegram", "whatsapp": "WhatsApp", "signal": "Signal",
          "instagram": "Instagram", "facebook": "Facebook / Messenger", "other": "Інше посилання"}
WHO = ("Учень", "Мама", "Тато", "Бабуся", "Дідусь", "Інше")
STUDENT = "Учень"         # the child's own contact goes first: when a child is late, they are the first to ask
MAX_CONTACTS = 10
MAX_LEN = 200


@dataclass(frozen=True)
class Action:
    kind: str       # phone | viber | telegram | whatsapp | signal | instagram | facebook | other
    label: str      # button text
    href: str


@dataclass
class Person:
    title: str                                           # «Мама · Олена»
    actions: list[Action] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)       # what could not become a link — shown as text, not lost


# --- Cleaning ---------------------------------------------------------------------------------

def _text(value, limit: int = MAX_LEN) -> str:
    return " ".join(str(value or "").split())[:limit]


def clean(raw) -> list[dict]:
    """What the profile form sent → a list that is safe to store: known fields only, short strings, no empty contacts."""
    out = []
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        c = {f: _text(item.get(f), 40 if f == "who" else MAX_LEN) for f in FIELDS}
        if any(c[f] for f in FIELDS if f != "who"):
            out.append(c)
        if len(out) == MAX_CONTACTS:
            break
    return out


def load(text: str | None) -> list[dict]:
    try:
        return clean(json.loads(text or "[]"))
    except ValueError:
        return []


def dumps(contacts: list[dict]) -> str:
    return json.dumps(contacts, ensure_ascii=False) if contacts else "[]"


def ordered(contacts: list[dict]) -> list[dict]:
    """The child's own contacts first, then the rest in the order they were added."""
    return sorted(contacts, key=lambda c: c.get("who") != STUDENT)


def _key(c: dict) -> str:
    return phone(c.get("phone", "")) or re.sub(r"\D", "", c.get("phone", "")) or \
        f"{c.get('who', '').casefold()}|{c.get('name', '').casefold()}"


def union(keep: list[dict], extra: list[dict]) -> list[dict]:
    """Contacts of two records of one child: `keep` plus those from `extra` it does not have (same phone, or the
    same who + name when there is no phone)."""
    have = {_key(c) for c in keep}
    return (keep + [c for c in extra if _key(c) not in have])[:MAX_CONTACTS]


# --- Numbers, nicks, links ----------------------------------------------------------------------

def phone(value: str) -> str:
    """An international number «+380501234567», or '' when the text is not a phone number."""
    s = (value or "").strip()
    if not re.fullmatch(r"\+?[\d\s\-().]{7,25}", s):
        return ""
    digits = re.sub(r"\D", "", s)
    if s.startswith("+"):
        ok = 8 <= len(digits) <= 15
    elif digits.startswith("00"):                 # 00 + country code
        digits = digits[2:]
        ok = 8 <= len(digits) <= 15
    elif len(digits) == 10 and digits.startswith("0"):
        digits = DEFAULT_CC + digits[1:]          # written the local way, with the trunk 0
        ok = True
    else:                                         # a country code without «+»; shorter numbers are too ambiguous
        ok = not digits.startswith("0") and 11 <= len(digits) <= 15
    return f"+{digits}" if ok else ""


def _url(value: str):
    """A parsed http(s) link; a bare «t.me/nick» counts as https. None when the text is not a link."""
    s = (value or "").strip()
    if not re.match(r"(?i)https?://", s):
        if " " in s or not re.match(r"(?i)[a-z0-9-]+(\.[a-z0-9-]+)+/", s):
            return None
        s = "https://" + s
    u = urlsplit(s)
    if u.scheme.lower() not in ("http", "https") or not u.hostname:
        return None
    return u


def _host(u) -> str:
    """The host without «www.» and the mobile «m.» (m.facebook.com → facebook.com, but m.me stays m.me)."""
    h = u.hostname.lower()
    for prefix in ("www.", "m."):
        if h.startswith(prefix) and "." in h[len(prefix):]:
            h = h[len(prefix):]
    return h


def _https(u) -> str:
    """The link again, always https, from its parsed parts."""
    rest = u.path or "/"
    if u.query:
        rest += "?" + u.query
    if u.fragment:
        rest += "#" + u.fragment
    return f"https://{u.hostname.lower()}{rest}"


NICK = re.compile(r"[A-Za-z0-9_.]{2,64}")


def _nick(value: str) -> str:
    s = (value or "").strip().lstrip("@")
    return s if NICK.fullmatch(s) else ""


def _first_segment(u, skip: tuple[str, ...] = ()) -> str:
    parts = [p for p in u.path.split("/") if p]
    while parts and parts[0].lower() in skip:
        parts = parts[1:]
    return _nick(parts[0]) if parts else ""


def _viber(v: str) -> Action | None:
    if p := phone(v):
        return Action("viber", "Viber", "viber://chat?number=" + quote(p, safe=""))
    u = _url(v)
    if u and _host(u) in ("viber.com", "invite.viber.com", "vb.me"):
        return Action("viber", "Viber", _https(u))
    return None


def _telegram(v: str) -> Action | None:
    if p := phone(v):
        return Action("telegram", "Telegram", f"https://t.me/{p}")
    u = _url(v)
    nick = _first_segment(u) if u and _host(u) in ("t.me", "telegram.me") else "" if u else _nick(v)
    return Action("telegram", "Telegram", f"https://t.me/{nick}") if nick else None


def _whatsapp(v: str) -> Action | None:
    if p := phone(v):
        return Action("whatsapp", "WhatsApp", f"https://wa.me/{p[1:]}")
    u = _url(v)
    if u and _host(u) in ("wa.me", "api.whatsapp.com", "whatsapp.com", "chat.whatsapp.com"):
        return Action("whatsapp", "WhatsApp", _https(u))
    return None


def _signal(v: str) -> Action | None:
    if p := phone(v):
        return Action("signal", "Signal", f"https://signal.me/#p/{p}")
    u = _url(v)
    if u and _host(u) in ("signal.me", "signal.group"):
        return Action("signal", "Signal", _https(u))
    return None


def _instagram(v: str) -> Action | None:
    u = _url(v)
    if u:
        nick = _first_segment(u, skip=("m",)) if _host(u) in ("instagram.com", "instagr.am", "ig.me") else ""
    else:
        nick = _nick(v)
    return Action("instagram", "Instagram", f"https://ig.me/m/{nick}") if nick else None


def _facebook(v: str) -> Action | None:
    u = _url(v)
    if u is None:
        nick = _nick(v)
        return Action("facebook", "Messenger", f"https://m.me/{nick}") if nick else None
    host = _host(u)
    if host in ("m.me", "messenger.com"):
        nick = _first_segment(u, skip=("t",))
        return Action("facebook", "Messenger", f"https://m.me/{nick}") if nick else None
    if host not in ("facebook.com", "fb.com"):
        return None
    if u.path.rstrip("/") == "/profile.php":
        pid = parse_qs(u.query).get("id", [""])[0]
        return Action("facebook", "Facebook, профіль", f"https://www.facebook.com/profile.php?id={pid}") \
            if pid.isdigit() else None
    nick = _first_segment(u)
    if nick and nick.lower() not in ("people", "groups", "pages", "share", "messages"):
        return Action("facebook", "Messenger", f"https://m.me/{nick}")
    return Action("facebook", "Facebook, профіль", _https(u))     # a link Messenger cannot open — the page itself


def _other(v: str) -> Action | None:
    s = (v or "").strip()
    if not re.match(r"(?i)https?://", s):
        return None
    u = _url(s)
    return Action("other", _host(u), _https(u)) if u else None


BUILDERS = {"viber": _viber, "telegram": _telegram, "whatsapp": _whatsapp, "signal": _signal,
            "instagram": _instagram, "facebook": _facebook, "other": _other}


def person(c: dict) -> Person:
    who, name = c.get("who", ""), c.get("name", "")
    p = Person(" · ".join(x for x in (who, name) if x) or "Контакт")
    if c.get("phone"):
        num = phone(c["phone"])
        dial = num or re.sub(r"[^\d+]", "", c["phone"])     # a local number still dials from a phone
        if len(dial.lstrip("+")) >= 3:
            p.actions.append(Action("phone", "Подзвонити", f"tel:{dial}"))
        else:
            p.notes.append(f"Телефон: {c['phone']}")
    for f in NETWORKS:
        if not c.get(f):
            continue
        a = BUILDERS[f](c[f])
        if a:
            p.actions.append(a)
        else:
            p.notes.append(f"{LABELS[f]}: {c[f]}")
    return p


def people(contacts: list[dict]) -> list[Person]:
    return [person(c) for c in ordered(contacts)]
