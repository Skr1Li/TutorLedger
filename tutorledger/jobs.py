"""Combined actions: calendar sync + sheet update + report."""
from __future__ import annotations

import json
import re
import sqlite3
from datetime import date, datetime
from pathlib import Path

from . import crypto, matching
from .calendar_sync import sync_calendar
from .config import KYIV, Settings
from .google import GoogleClient, GoogleError, TokenRevoked
from .ledger import MONTHS, add_months, last_day, load_lessons, month_bounds, month_report
from .sheets import LayoutError, sync_month
from .template import spreadsheet_body

SHEET_ID_RE = re.compile(r"/spreadsheets/d/([a-zA-Z0-9_-]{20,})")


def parse_sheet_id(text: str) -> str | None:
    text = text.strip()
    m = SHEET_ID_RE.search(text)
    if m:
        return m.group(1)
    if re.fullmatch(r"[a-zA-Z0-9_-]{20,}", text):
        return text
    return None


def client_for(settings: Settings, user: sqlite3.Row) -> GoogleClient | None:
    if settings.demo:
        from .demo import FAKE
        return FAKE  # type: ignore[return-value]
    if not user["refresh_token"]:
        return None
    token = crypto.decrypt(settings.secret_key, user["refresh_token"])
    if not token:
        return None
    return GoogleClient(settings.google_client_id, settings.google_client_secret, token)


def is_report_day(d: date) -> bool:
    """The 15th and the last day of the month (28/29/30/31)."""
    return d.day == 15 or d.day == last_day(d.year, d.month)


def auto_run_due(now: datetime, last_run: str | None) -> bool:
    """Is it time for the automatic update: a report day, after 22:00 Kyiv time, and not run yet today."""
    return is_report_day(now.date()) and now.hour >= 22 and last_run != now.date().isoformat()


BACKUP_HOUR = 0      # every night right after midnight Kyiv time — before the night power-off (deploy/night-off.*)
BACKUP_KEEP = 30     # nightly copies kept on the server (7 in the flash-drive era); Google Drive keeps its own 30 days


def backup_path(settings: Settings, day: date) -> Path:
    return settings.data_dir / "backups" / f"tutorledger-{day.isoformat()}.sqlite3"


def backup_due(settings: Settings, now: datetime) -> bool:
    return now.hour >= BACKUP_HOUR and not backup_path(settings, now.date()).exists()


def backup_db(settings: Settings, day: date, keep: int = BACKUP_KEEP) -> Path:
    """A consistent copy of the database (SQLite backup API, works during writes) in data/backups/.
    The file appears under its final name only when complete, so rclone never picks up half of it."""
    target = backup_path(settings, day)
    target.parent.mkdir(exist_ok=True)
    tmp = target.with_name(target.name + ".tmp")
    src = sqlite3.connect(settings.db_path)
    dst = sqlite3.connect(tmp)
    try:
        src.backup(dst)
        dst.execute("PRAGMA journal_mode=DELETE")   # one self-contained file, no -wal
    finally:
        dst.close()
        src.close()
    tmp.replace(target)
    for old in sorted(target.parent.glob("tutorledger-*.sqlite3"))[:-keep]:
        old.unlink()
    return target


def kyiv_now() -> datetime:
    return datetime.now(KYIV)


def log(conn: sqlite3.Connection, user_id: int, kind: str, trigger: str, ok: bool, summary: dict) -> None:
    conn.execute(
        "INSERT INTO sync_log(user_id, kind, trigger, ok, summary) VALUES (?,?,?,?,?)",
        (user_id, kind, trigger, int(ok), json.dumps(summary, ensure_ascii=False, default=str)),
    )
    # Keep the database small: the last 60 entries per person.
    conn.execute(
        "DELETE FROM sync_log WHERE user_id=? AND id NOT IN "
        "(SELECT id FROM sync_log WHERE user_id=? ORDER BY id DESC LIMIT 60)",
        (user_id, user_id),
    )


def refresh_calendar(conn: sqlite3.Connection, settings: Settings, user: sqlite3.Row, today: date | None = None) -> dict:
    client = client_for(settings, user)
    if client is None:
        raise TokenRevoked(401, "Немає доступу до Google — увійдіть ще раз")
    return sync_calendar(conn, user, client, today or kyiv_now().date())


def update_sheet(
    conn: sqlite3.Connection, settings: Settings, user_id: int, *, trigger: str,
    months: list[tuple[int, int]] | None = None, today: date | None = None, force: bool = False,
    planned: bool | None = None,
) -> dict:
    """Updates the month tabs and returns a short report (also stored in the update log). `planned`: write
    unmarked lessons too (blue italic); None = the teacher's saved choice (`users.sheet_planned`)."""
    today = today or kyiv_now().date()
    user = conn.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
    if planned is None:
        planned = bool(user["sheet_planned"])
    summary: dict = {"date": today.isoformat(), "months": [], "problems": [], "planned": planned}
    ok = True
    try:
        if not user["sheet_id"]:
            raise LayoutError("Не прив'язано таблицю в налаштуваннях")
        client = client_for(settings, user)
        if client is None:
            raise TokenRevoked(401, "Немає доступу до Google — увійдіть ще раз")
        if user["calendar_id"]:
            summary["calendar"] = sync_calendar(conn, user, client, today)
            user = conn.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
        # Fresh list of full names from the sheet + automatic matching of children without one
        roster = matching.read_roster(client, user["sheet_id"], today)
        conn.execute("BEGIN")
        try:
            matching.save_roster(conn, user_id, roster)
            summary["matched_auto"] = matching.apply_confident(conn, user_id, roster)
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        if months is None:
            months = [(today.year, today.month), add_months(today.year, today.month, 1)]
        for y, m in months:
            start, end = month_bounds(y, m)
            lessons = load_lessons(conn, user, start, end)
            money = month_report(lessons, y, m)
            item = {
                "month": f"{MONTHS[m - 1]} {y}",
                "total": money.total,
                "planned": money.planned,
                "earned": money.earned,
                "first_half": round(money.earned_first_half + money.planned_first_half, 2),
                "first_half_planned": money.planned_first_half,
            }
            try:
                rep = sync_month(conn, client, user, user["sheet_id"], lessons, y, m, force=force, planned=planned)
                item["sheet"] = rep.as_dict()
                if rep.errors:
                    ok = False
            except LayoutError as e:
                ok = False
                item["error"] = str(e)
            summary["months"].append(item)
        missing = sorted({n for it in summary["months"] for n in it.get("sheet", {}).get("missing_pib", [])})
        summary["missing_pib"] = missing
        summary["show_first_half"] = today.day == 15
    except (GoogleError, LayoutError, ValueError) as e:
        ok = False
        summary["problems"].append(str(e))
    log(conn, user_id, "sheet", trigger, ok, summary)
    return {"ok": ok, **summary}


def create_spreadsheet(conn: sqlite3.Connection, settings: Settings, user: sqlite3.Row, today: date | None = None) -> str:
    today = today or kyiv_now().date()
    client = client_for(settings, user)
    if client is None:
        raise TokenRevoked(401, "Немає доступу до Google — увійдіть ще раз")
    people = [
        (r["full_name"], r["grade"])
        for r in conn.execute(
            """SELECT DISTINCT c.full_name, c.grade FROM children c
               JOIN title_members tm ON tm.child_id=c.id JOIN titles t ON t.id=tm.title_id
               WHERE c.user_id=? AND c.full_name<>'' AND t.hidden=0 ORDER BY c.full_name""",
            (user["id"],),
        )
    ]
    body = spreadsheet_body("Облік уроків", today.year, today.month, people, user["rate_ind"], user["rate_grp"])
    res = client.create_spreadsheet(body)
    sid = res["spreadsheetId"]
    conn.execute("UPDATE users SET sheet_id=? WHERE id=?", (sid, user["id"]))
    return sid


def run_scheduled(conn: sqlite3.Connection, settings: Settings, now: datetime | None = None, *, ignore_day: bool = False) -> list[dict]:
    """Called by the timer every evening after 22:00 Kyiv time; only does work on report days."""
    now = now or kyiv_now()
    if not ignore_day and (not is_report_day(now.date()) or now.hour < 22):
        return []
    results = []
    for user in conn.execute("SELECT id, email FROM users WHERE sheet_id IS NOT NULL AND refresh_token IS NOT NULL").fetchall():
        res = update_sheet(conn, settings, user["id"], trigger="auto", today=now.date())
        results.append({"email": user["email"], **res})
    return results
