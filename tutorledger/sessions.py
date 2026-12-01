"""Sign-in sessions: which devices a person is signed in on, with a way to end any of them
(like "Active sessions" in Telegram).

The signed cookie holds a random session token, the database only its SHA-256: even a copy of the database
cannot be used to forge someone's session. An ended session disappears from the table, and the next request
with that cookie goes to the sign-in page.
"""
from __future__ import annotations

import hashlib
import re
import secrets
import sqlite3
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone

from .config import KYIV

LIFETIME = timedelta(days=60)          # like the cookie's Max-Age: no visit for 60 days ends the session
UNUSED_FOR = timedelta(hours=1)        # a session whose cookie never came back is dropped after this
TOUCH_EVERY = timedelta(minutes=15)    # last_seen is written no more often: the server runs from a slow flash drive
UA_MAX = 400


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _utc(value: str) -> datetime:
    # SQLite's datetime('now') is UTC without a zone
    return datetime.fromisoformat(value).replace(tzinfo=timezone.utc)


def start(conn: sqlite3.Connection, user_id: int, user_agent: str, replaces: str | None = None) -> str:
    """New session; returns the token for the cookie. `replaces` — the token this browser had before (signing in
    again from the same browser replaces its session instead of adding one more)."""
    token = secrets.token_urlsafe(32)
    conn.execute("DELETE FROM sessions WHERE last_seen < datetime('now', ?) OR (used=0 AND created_at < datetime('now', ?))",
                 (f"-{LIFETIME.days} days", f"-{int(UNUSED_FOR.total_seconds())} seconds"))
    if replaces:
        # the browser holds this token and is about to get a new one: the old session would only hang in the list
        conn.execute("DELETE FROM sessions WHERE token_hash=?", (_hash(replaces),))
    conn.execute("INSERT INTO sessions(token_hash, user_id, user_agent, used) VALUES (?,?,?,0)",
                 (_hash(token), user_id, user_agent[:UA_MAX]))
    return token


def check(conn: sqlite3.Connection, user_id: int, token: str, user_agent: str) -> tuple[sqlite3.Row | None, bool]:
    """(session, whether the visit was recorded). None — no such session or it has expired.
    A visit is recorded at most once per TOUCH_EVERY; at that point the server also extends the cookie by 60 days."""
    row = conn.execute("SELECT * FROM sessions WHERE token_hash=? AND user_id=?",
                       (_hash(token), user_id)).fetchone()
    if row is None:
        return None, False
    age = datetime.now(timezone.utc) - _utc(row["last_seen"])
    if age > LIFETIME:
        conn.execute("DELETE FROM sessions WHERE id=?", (row["id"],))
        return None, False
    user_agent = user_agent[:UA_MAX]
    if not row["used"] or age >= TOUCH_EVERY or (user_agent and user_agent != row["user_agent"]):
        try:
            conn.execute("UPDATE sessions SET last_seen=datetime('now'), user_agent=?, used=1 WHERE id=?",
                         (user_agent or row["user_agent"], row["id"]))
            return row, True
        except sqlite3.OperationalError:
            pass   # database busy — no harm, record it next time
    return row, False


def end_token(conn: sqlite3.Connection, token: str) -> None:
    conn.execute("DELETE FROM sessions WHERE token_hash=?", (_hash(token),))


def end(conn: sqlite3.Connection, user_id: int, session_id: int) -> bool:
    return conn.execute("DELETE FROM sessions WHERE id=? AND user_id=?", (session_id, user_id)).rowcount > 0


def end_others(conn: sqlite3.Connection, user_id: int, keep_id: int) -> int:
    return conn.execute("DELETE FROM sessions WHERE user_id=? AND id<>?", (user_id, keep_id)).rowcount


# --- How a session is shown to a person --------------------------------------------------------

@dataclass
class Device:
    id: int
    current: bool
    kind: str       # phone | tablet | computer
    device: str     # iPhone, Mac, Windows…
    browser: str    # Safari, Chrome…
    last_seen: datetime
    created: datetime

    @property
    def icon(self) -> str:
        """Icon name from templates/_icons.html."""
        return {"computer": "laptop", "tablet": "tablet"}.get(self.kind, "phone")


IPAD_MARK = " (iPad)"   # app.js sets the tl_ipad cookie: iPadOS Safari sends a Mac User-Agent, but a Mac has no touch screen


def with_device_hint(user_agent: str, ipad_cookie: str | None) -> str:
    """User-Agent as stored for a session: an iPad that introduces itself as a Mac gets IPAD_MARK."""
    if ipad_cookie == "1" and "Macintosh" in user_agent and IPAD_MARK not in user_agent:
        return user_agent[:UA_MAX - len(IPAD_MARK)] + IPAD_MARK
    return user_agent


def in_app_browser(user_agent: str) -> bool:
    """A browser built into another app (Telegram, Instagram…). They often forget the sign-in when closed.
    iOS Safari (and SFSafariViewController) always report the frozen build «Mobile/15E148»; an app's own
    WKWebView that appends «Version/… Mobile/<real build> Safari/…» shows a different build."""
    ua = user_agent or ""
    if any(t in ua for t in ("Telegram", "FBAN", "FBAV", "Instagram", "Line/", "MicroMessenger", "; wv)")):
        return True
    if ("iPhone" in ua or "iPad" in ua) and "CriOS" not in ua and "FxiOS" not in ua:
        m = re.search(r"Mobile/(\w+)", ua)
        return bool(m and m.group(1) != "15E148")
    return False


def describe(user_agent: str) -> tuple[str, str, str]:
    """(kind, device, browser) from the User-Agent. No external databases — only the common cases."""
    ua = user_agent or ""
    if "iPhone" in ua:
        kind, device = "phone", "iPhone"
    elif "iPad" in ua:
        kind, device = "tablet", "iPad"
    elif "Android" in ua:
        kind, device = ("phone", "Android") if "Mobile" in ua else ("tablet", "Android-планшет")
    elif "Macintosh" in ua or "Mac OS X" in ua:
        kind, device = "computer", "Mac"
    elif "Windows" in ua:
        kind, device = "computer", "Windows"
    elif "CrOS" in ua:
        kind, device = "computer", "Chromebook"
    elif "Linux" in ua:
        kind, device = "computer", "Linux"
    else:
        kind, device = "computer", "Невідомий пристрій"

    for token, name in (("EdgiOS", "Edge"), ("EdgA/", "Edge"), ("Edg/", "Edge"), ("OPR/", "Opera"),
                        ("OPiOS", "Opera"), ("SamsungBrowser", "Samsung Internet"), ("YaBrowser", "Яндекс"),
                        ("FxiOS", "Firefox"), ("Firefox/", "Firefox"), ("CriOS", "Chrome"), ("Chrome/", "Chrome")):
        if token in ua:
            return kind, device, name
    if "Safari/" in ua or (device in ("iPhone", "iPad", "Mac") and "AppleWebKit" in ua):
        return kind, device, "Safari"
    m = re.match(r"([\w.-]+)/[\d.]+", ua)
    return kind, device, (m.group(1) if m and m.group(1) != "Mozilla" else "браузер")


def devices(conn: sqlite3.Connection, user_id: int, current_id: int) -> list[Device]:
    """The current session first, then the most recently active."""
    out = []
    for r in conn.execute("SELECT * FROM sessions WHERE user_id=? ORDER BY last_seen DESC, id DESC", (user_id,)):
        kind, device, browser = describe(r["user_agent"])
        out.append(Device(r["id"], r["id"] == current_id, kind, device, browser,
                          _utc(r["last_seen"]).astimezone(KYIV), _utc(r["created_at"]).astimezone(KYIV)))
    out.sort(key=lambda d: not d.current)
    return out


WEEKDAYS_SHORT = ["пн", "вт", "ср", "чт", "пт", "сб", "нд"]


def when(moment: datetime, today: date) -> str:
    """Like Telegram: today — the time, this week — the weekday, otherwise — the date."""
    d = moment.date()
    if d == today:
        return moment.strftime("%H:%M")
    if d == today - timedelta(days=1):
        return "вчора"
    if today - d < timedelta(days=7):
        return WEEKDAYS_SHORT[d.weekday()]
    return d.strftime("%d.%m.%Y") if d.year != today.year else d.strftime("%d.%m")
