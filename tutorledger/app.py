"""Вебзастосунок «Журнал уроків»."""
from __future__ import annotations

import csv
import io
import json
import logging
import secrets
import sqlite3
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlparse

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.sessions import SessionMiddleware

from . import calendars as cals_mod
from . import crypto, google, jobs, matching, stats
from .config import DEFAULT_RATE_GRP, DEFAULT_RATE_IND, Settings, load_settings
from .db import connect, init_db, tx
from .ledger import (
    CANCELLED_BY, FORMATS, MONTHS, MONTHS_GEN, PALETTE, WEEKDAYS, add_months, attach_previous, canonical_title_id,
    find_or_create_child, fmt_hours, fmt_money, is_orphan, load_lessons, merge_children,
    merge_titles, month_bounds, month_report, export_rows, save_mark, week_start,
)

log = logging.getLogger("tutorledger")
HERE = Path(__file__).parent
CAL_STALE = timedelta(minutes=10)


class NeedLogin(Exception):
    pass


class Forbidden(Exception):
    pass


@dataclass
class Ctx:
    viewer: sqlite3.Row
    owner: sqlite3.Row
    teachers: list = field(default_factory=list)   # для перемикача журналів (лише адмінам)

    @property
    def readonly(self) -> bool:
        return self.viewer["id"] != self.owner["id"]

    @property
    def is_admin(self) -> bool:
        return self.viewer["role"] == "admin"


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or load_settings()
    if not settings.secret_key:
        raise RuntimeError("SECRET_KEY не задано (.env)")
    init_db(settings.db_path)
    app = FastAPI(title="Журнал уроків", docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(
        SessionMiddleware, secret_key=settings.secret_key, session_cookie="tl_session",
        max_age=60 * 60 * 24 * 60, same_site="lax", https_only=settings.base_url.startswith("https"),
    )
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
    templates = Jinja2Templates(directory=HERE / "templates")
    # На робочому сервері шаблони читаються один раз: інакше під час оновлення новий шаблон
    # може підхопитися раніше за новий код (так було з фільтром plural).
    templates.env.auto_reload = settings.demo
    templates.env.filters["hours"] = fmt_hours
    templates.env.filters["money"] = fmt_money
    templates.env.filters["mask"] = stats.mask
    templates.env.filters["plural"] = _plural
    templates.env.globals.update(MONTHS=MONTHS, MONTHS_GEN=MONTHS_GEN, WEEKDAYS=WEEKDAYS,
                                 CANCELLED_BY=CANCELLED_BY, PALETTE=PALETTE, DEMO=settings.demo,
                                 FORMATS=FORMATS)
    base_origin = "{0.scheme}://{0.netloc}".format(urlparse(settings.base_url))
    hsts = settings.base_url.startswith("https://")

    def db() -> sqlite3.Connection:
        return connect(settings.db_path)

    # --- службове ---------------------------------------------------------------
    @app.middleware("http")
    async def same_origin(request: Request, call_next):
        # Друга лінія захисту від CSRF (перша — кука SameSite=Lax): POST лише з нашої адреси.
        if request.method == "POST":
            origin = request.headers.get("origin")
            if origin and origin != base_origin:
                return JSONResponse({"error": "Невірне джерело запиту"}, status_code=403)
        response = await call_next(request)
        h = response.headers
        h.setdefault("X-Content-Type-Options", "nosniff")
        h.setdefault("X-Frame-Options", "DENY")
        h.setdefault("Referrer-Policy", "same-origin")
        h.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        h.setdefault("Content-Security-Policy",
                     "frame-ancestors 'none'; base-uri 'self'; form-action 'self'; object-src 'none'")
        if hsts:
            h.setdefault("Strict-Transport-Security", "max-age=31536000")
        return response

    @app.exception_handler(NeedLogin)
    async def _need_login(request: Request, exc: NeedLogin):
        if request.url.path.startswith("/api/"):
            return JSONResponse({"error": "Потрібно увійти"}, status_code=401)
        return RedirectResponse("/login", status_code=303)

    @app.exception_handler(Forbidden)
    async def _forbidden(request: Request, exc: Forbidden):
        msg = str(exc) or "Недостатньо прав"
        if request.url.path.startswith("/api/"):
            return JSONResponse({"error": msg}, status_code=403)
        return HTMLResponse(f"<p>{msg}</p><p><a href='/'>На головну</a></p>", status_code=403)

    def ctx(request: Request, conn: sqlite3.Connection) -> Ctx:
        uid = request.session.get("uid")
        if not uid:
            raise NeedLogin()
        viewer = conn.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
        if viewer is None or not _allowed(conn, viewer["email"]):
            request.session.clear()
            raise NeedLogin()
        owner = viewer
        teachers: list = []
        if viewer["role"] == "admin":
            teachers = conn.execute(
                "SELECT * FROM users WHERE id<>? AND (role='tutor' OR calendar_id IS NOT NULL) "
                "ORDER BY name COLLATE NOCASE, email", (viewer["id"],)).fetchall()
            as_uid = request.session.get("as_uid")
            if as_uid:
                owner = conn.execute("SELECT * FROM users WHERE id=?", (as_uid,)).fetchone() or viewer
            elif not viewer["calendar_id"] and teachers:
                # адмін без власних уроків одразу бачить журнал першого вчителя
                owner = next((t for t in teachers if t["calendar_id"]), teachers[0])
        return Ctx(viewer, owner, teachers)

    def editable(c: Ctx) -> None:
        if c.readonly:
            raise Forbidden("Перегляд чужого журналу — лише читання")

    def _allowed(conn: sqlite3.Connection, email: str) -> bool:
        email = email.lower()
        if email in settings.admin_emails:
            return True
        return conn.execute("SELECT 1 FROM allowlist WHERE email=?", (email,)).fetchone() is not None

    def render(request: Request, name: str, c: Ctx | None, **kw) -> HTMLResponse:
        return templates.TemplateResponse(request, name, {"c": c, "today": jobs.kyiv_now().date(), **kw})

    def maybe_refresh_calendar(conn: sqlite3.Connection, c: Ctx, force: bool = False) -> str | None:
        user = c.owner
        if not user["calendar_id"]:
            return None
        last = user["last_cal_sync"]
        if not force and last:
            # last_cal_sync пише SQLite datetime('now') — це UTC без поясу
            last_dt = datetime.fromisoformat(last).replace(tzinfo=timezone.utc)
            if datetime.now(timezone.utc) - last_dt < CAL_STALE:
                return None
        try:
            jobs.refresh_calendar(conn, settings, user)
        except google.TokenRevoked:
            return "Доступ до Google закінчився — вийдіть і увійдіть ще раз."
        except (google.GoogleError, ValueError) as e:
            log.warning("calendar sync failed for %s: %s", user["email"], e)
            return f"Не вдалося оновити календар: {e}"
        return None

    # --- вхід -------------------------------------------------------------------
    @app.get("/login", response_class=HTMLResponse)
    def login(request: Request, error: str = ""):
        return render(request, "login.html", None, error=error,
                      google_ready=bool(settings.google_client_id and settings.google_client_secret))

    @app.get("/auth/start")
    def auth_start(request: Request):
        state = secrets.token_urlsafe(24)
        request.session["oauth_state"] = state
        return RedirectResponse(google.auth_url(settings.google_client_id, settings.redirect_uri, state), status_code=303)

    @app.get("/auth/callback")
    def auth_callback(request: Request, code: str = "", state: str = "", error: str = ""):
        if error or not code:
            return RedirectResponse("/login?error=" + (error or "cancelled"), status_code=303)
        if not state or state != request.session.pop("oauth_state", None):
            return RedirectResponse("/login?error=state", status_code=303)
        try:
            tokens = google.exchange_code(settings.google_client_id, settings.google_client_secret, settings.redirect_uri, code)
            info = google.userinfo(tokens["access_token"])
        except google.GoogleError as e:
            log.warning("oauth failed: %s", e)
            return RedirectResponse("/login?error=google", status_code=303)
        email = (info.get("email") or "").lower()
        if info.get("email_verified") is not True or not email:
            return RedirectResponse("/login?error=email", status_code=303)
        conn = db()
        try:
            if not _allowed(conn, email):
                return RedirectResponse("/login?error=denied", status_code=303)
            granted = set(tokens.get("scope", "").split())
            missing = [s for s in google.SCOPES[3:] if s not in granted]
            role_row = conn.execute("SELECT role FROM allowlist WHERE email=?", (email,)).fetchone()
            role = "admin" if email in settings.admin_emails else (role_row["role"] if role_row else "tutor")
            with tx(conn):
                conn.execute(
                    """INSERT INTO users(email, name, role, rate_ind, rate_grp) VALUES (?,?,?,?,?)
                       ON CONFLICT(email) DO UPDATE SET name=excluded.name, role=excluded.role""",
                    (email, info.get("name", ""), role, DEFAULT_RATE_IND, DEFAULT_RATE_GRP),
                )
                if tokens.get("refresh_token"):
                    conn.execute("UPDATE users SET refresh_token=? WHERE email=?",
                                 (crypto.encrypt(settings.secret_key, tokens["refresh_token"]), email))
            user = conn.execute("SELECT * FROM users WHERE email=?", (email,)).fetchone()
        finally:
            conn.close()
        request.session.clear()
        request.session["uid"] = user["id"]
        if missing:
            return RedirectResponse("/settings?warn=scopes", status_code=303)
        if user["calendar_id"] or user["role"] == "admin":
            return RedirectResponse("/", status_code=303)
        return RedirectResponse("/setup", status_code=303)

    @app.post("/logout")
    def logout(request: Request):
        request.session.clear()
        return RedirectResponse("/login", status_code=303)

    # --- розклад ------------------------------------------------------------------
    @app.get("/", response_class=HTMLResponse)
    def schedule(request: Request, view: str = "week", d: str = "", refresh: int = 0):
        conn = db()
        try:
            c = ctx(request, conn)
            warning = maybe_refresh_calendar(conn, c, force=bool(refresh))
            c = ctx(request, conn)
            today = jobs.kyiv_now().date()
            anchor = _parse_date(d) or today
            if view == "month":
                start, end = month_bounds(anchor.year, anchor.month)
                prev_d = date(*add_months(anchor.year, anchor.month, -1), 1)
                next_d = date(*add_months(anchor.year, anchor.month, 1), 1)
                label = f"{MONTHS[anchor.month - 1]} {anchor.year}"
            else:
                view = "week"
                start = week_start(anchor)
                end = start + timedelta(days=7)
                prev_d, next_d = start - timedelta(days=7), start + timedelta(days=7)
                last = end - timedelta(days=1)
                label = f"{start.day} {MONTHS_GEN[start.month - 1]} – {last.day} {MONTHS_GEN[last.month - 1]}"
            lessons = load_lessons(conn, c.owner, start, end)
            attach_previous(conn, c.owner, lessons)
            days: dict[date, list] = {}
            for i in range((end - start).days):
                days[start + timedelta(days=i)] = []
            for lesson in lessons:
                days.setdefault(lesson.day, []).append(lesson)
            now = jobs.kyiv_now()
            todays = load_lessons(conn, c.owner, today, today + timedelta(days=1))
            attach_previous(conn, c.owner, todays)
            first = next((l for l in todays if l.end > now and l.status != "cancelled"), None)
            last_report = conn.execute(
                "SELECT * FROM sync_log WHERE user_id=? AND kind='sheet' ORDER BY id DESC LIMIT 1", (c.owner["id"],)
            ).fetchone()
            return render(request, "schedule.html", c, view=view, days=days, label=label,
                          prev_d=prev_d, next_d=next_d, first=first, warning=warning, now=now,
                          anchor=anchor, last_report=_report(last_report),
                          lessons_json=json.dumps({l.event_id: _lesson_json(l) for l in lessons + todays},
                                                  ensure_ascii=False).replace("</", "<\\/"))
        finally:
            conn.close()

    @app.post("/api/mark")
    async def api_mark(request: Request):
        body = await request.json()
        conn = db()
        try:
            c = ctx(request, conn)
            exists = conn.execute("SELECT 1 FROM events WHERE user_id=? AND event_id=?",
                                  (c.owner["id"], body.get("event_id", ""))).fetchone()
            if not exists:
                return JSONResponse({"error": "Урок не знайдено"}, status_code=404)
            status = body.get("status") or None
            if c.readonly:
                # Адмін у журналі вчителя може лише скасувати урок або повернути скасований.
                if not c.is_admin:
                    raise Forbidden("Перегляд чужого журналу — лише читання")
                old = conn.execute("SELECT * FROM marks WHERE user_id=? AND event_id=?",
                                   (c.owner["id"], body["event_id"])).fetchone()
                if status == "cancelled" or (status is None and old and old["status"] == "cancelled"):
                    try:
                        with tx(conn):
                            save_mark(conn, c.owner["id"], body["event_id"], status=status,
                                      cancelled_by=body.get("cancelled_by"), late=bool(body.get("late")),
                                      trial=bool(old["trial"]) if old else False,
                                      topic=old["topic"] if old else "", note=old["note"] if old else "",
                                      homework=old["homework"] if old else "",
                                      next_plan=old["next_plan"] if old else "",
                                      format=old["format"] if old else None, changed_by=c.viewer["email"])
                    except ValueError as e:
                        return JSONResponse({"error": str(e)}, status_code=400)
                    return {"ok": True}
                raise Forbidden("Адміністратор може лише скасувати урок або повернути скасований")
            try:
                with tx(conn):
                    save_mark(conn, c.owner["id"], body["event_id"], status=status,
                              cancelled_by=body.get("cancelled_by"), late=bool(body.get("late")),
                              trial=bool(body.get("trial")), topic=str(body.get("topic", ""))[:500],
                              note=str(body.get("note", ""))[:2000],
                              homework=str(body.get("homework", ""))[:2000],
                              next_plan=str(body.get("next_plan", ""))[:2000],
                              format=body.get("format") or None,
                              absent_child_ids=[int(x) for x in body.get("absent", [])]
                              if "absent" in body else None,
                              late_child_ids=[int(x) for x in body.get("absent_late", [])],
                              changed_by=c.viewer["email"])
            except ValueError as e:
                return JSONResponse({"error": str(e)}, status_code=400)
            return {"ok": True}
        finally:
            conn.close()

    # --- учні ---------------------------------------------------------------------
    @app.get("/students", response_class=HTMLResponse)
    def students(request: Request, hidden: int = 0):
        conn = db()
        try:
            c = ctx(request, conn)
            uid = c.owner["id"]
            titles = conn.execute(
                "SELECT * FROM titles WHERE user_id=? AND alias_of IS NULL ORDER BY hidden, title COLLATE NOCASE", (uid,)
            ).fetchall()
            aliases: dict[int, list] = {}
            for r in conn.execute("SELECT * FROM titles WHERE user_id=? AND alias_of IS NOT NULL", (uid,)):
                aliases.setdefault(canonical_title_id(conn, r["id"]), []).append(r)
            members: dict[int, list] = {}
            for r in conn.execute(
                """SELECT tm.title_id, tm.hours, c.* FROM title_members tm JOIN children c ON c.id=tm.child_id
                   WHERE c.user_id=? ORDER BY tm.position""", (uid,)):
                members.setdefault(r["title_id"], []).append(r)
            children = conn.execute(
                """SELECT c.*, (SELECT COUNT(*) FROM title_members tm JOIN titles t ON t.id=tm.title_id
                                 WHERE tm.child_id=c.id AND t.hidden=0) AS active
                   FROM children c WHERE c.user_id=? ORDER BY c.name COLLATE NOCASE""", (uid,)
            ).fetchall()
            today = jobs.kyiv_now().date()
            m_start, m_end = month_bounds(today.year, today.month)
            history = load_lessons(conn, c.owner, m_start - timedelta(days=730), m_end)
            confirmed = stats.confirmed_child_ids(conn, uid, history)
            real, unknown = stats.month_children([l for l in history if l.day >= m_start], confirmed)
            return render(request, "students.html", c, titles=titles, aliases=aliases, members=members,
                          children=children, show_hidden=bool(hidden), month_real=len(real),
                          month_unknown=len(unknown), month_label=f"{MONTHS[today.month - 1].lower()}")
        finally:
            conn.close()

    @app.post("/api/title/{title_id}")
    async def api_title(request: Request, title_id: int):
        body = await request.json()
        conn = db()
        try:
            c = ctx(request, conn)
            if "price" in body and not c.is_admin:
                raise Forbidden("Оплату за учня задає адміністратор")
            if not (c.is_admin and set(body) <= {"price"}):
                editable(c)
            uid = c.owner["id"]
            t = conn.execute("SELECT * FROM titles WHERE id=? AND user_id=?", (title_id, uid)).fetchone()
            if not t:
                return JSONResponse({"error": "Не знайдено"}, status_code=404)
            with tx(conn):
                if "merge_into" in body and body["merge_into"]:
                    target = conn.execute("SELECT id FROM titles WHERE id=? AND user_id=?",
                                          (int(body["merge_into"]), uid)).fetchone()
                    if not target:
                        return JSONResponse({"error": "Не знайдено"}, status_code=404)
                    merge_titles(conn, uid, title_id, target["id"])
                if body.get("unmerge"):
                    conn.execute("UPDATE titles SET alias_of=NULL WHERE id=? AND user_id=?", (title_id, uid))
                if "color" in body:
                    color = str(body["color"])[:9]
                    conn.execute("UPDATE titles SET color=? WHERE id=?", (color, title_id))
                if "hidden" in body:
                    conn.execute("UPDATE titles SET hidden=? WHERE id=?", (int(bool(body["hidden"])), title_id))
                if "price" in body:
                    price = _num(body["price"])
                    conn.execute("UPDATE titles SET price=? WHERE id=?", (price, title_id))
                for f in ("meet_url", "board_url"):
                    if f in body:
                        url = str(body[f]).strip()[:500]
                        if url and not url.lower().startswith(("http://", "https://")):
                            return JSONResponse({"error": "Посилання має починатися з https://"}, status_code=400)
                        conn.execute(f"UPDATE titles SET {f}=? WHERE id=?", (url, title_id))
                if "format" in body:
                    fmt = body["format"] if body["format"] in ("online", "offline") else ""
                    conn.execute("UPDATE titles SET format=? WHERE id=?", (fmt, title_id))
                if "add_member" in body and str(body["add_member"]).strip():
                    value = str(body["add_member"]).strip()
                    child_id = int(value) if value.isdigit() else find_or_create_child(conn, uid, value)
                    if not conn.execute("SELECT 1 FROM children WHERE id=? AND user_id=?", (child_id, uid)).fetchone():
                        return JSONResponse({"error": "Не знайдено"}, status_code=404)
                    pos = conn.execute("SELECT COALESCE(MAX(position),0)+1 FROM title_members WHERE title_id=?",
                                       (title_id,)).fetchone()[0]
                    conn.execute("INSERT OR IGNORE INTO title_members(title_id, child_id, position) VALUES (?,?,?)",
                                 (title_id, child_id, pos))
                if "remove_member" in body:
                    cid = int(body["remove_member"])
                    count = conn.execute("SELECT COUNT(*) FROM title_members WHERE title_id=?", (title_id,)).fetchone()[0]
                    if count <= 1:
                        return JSONResponse({"error": "У назві має лишитися хоча б одна дитина"}, status_code=400)
                    conn.execute("DELETE FROM title_members WHERE title_id=? AND child_id=?", (title_id, cid))
                    if is_orphan(conn, cid):
                        conn.execute("DELETE FROM children WHERE id=? AND user_id=?", (cid, uid))
                if "member_hours" in body:
                    for cid, h in body["member_hours"].items():
                        conn.execute("UPDATE title_members SET hours=? WHERE title_id=? AND child_id=?",
                                     (_num(h), title_id, int(cid)))
            return {"ok": True}
        finally:
            conn.close()

    @app.post("/api/child/{child_id}")
    async def api_child(request: Request, child_id: int):
        body = await request.json()
        conn = db()
        try:
            c = ctx(request, conn)
            editable(c)
            uid = c.owner["id"]
            ch = conn.execute("SELECT * FROM children WHERE id=? AND user_id=?", (child_id, uid)).fetchone()
            if not ch:
                return JSONResponse({"error": "Не знайдено"}, status_code=404)
            with tx(conn):
                if body.get("merge_into"):
                    merge_children(conn, uid, child_id, int(body["merge_into"]))
                    return {"ok": True}
                if "status" in body:
                    if body["status"] not in ("regular", "trial", "declined"):
                        return JSONResponse({"error": "status"}, status_code=400)
                    conn.execute("UPDATE children SET status=? WHERE id=?", (body["status"], child_id))
                if "goals" in body:
                    conn.execute("UPDATE children SET goals=? WHERE id=?", (str(body["goals"]).strip()[:2000], child_id))
                for f in ("full_name", "grade", "name", "school", "parent_name", "parent_phone", "level"):
                    if f in body:
                        val = " ".join(str(body[f]).split())[:200]
                        if f == "name" and not val:
                            continue
                        conn.execute(f"UPDATE children SET {f}=? WHERE id=?", (val, child_id))
            return {"ok": True}
        finally:
            conn.close()

    def _match_rows(conn: sqlite3.Connection, uid: int, roster: list) -> list[dict]:
        titles_of: dict[int, list[str]] = {}
        for r in conn.execute(
            """SELECT tm.child_id, t.title FROM title_members tm JOIN titles t ON t.id=tm.title_id
               WHERE t.user_id=? AND t.hidden=0 AND t.alias_of IS NULL ORDER BY t.title""", (uid,)):
            titles_of.setdefault(r["child_id"], []).append(r["title"])
        rows = []
        for ch in conn.execute("SELECT * FROM children WHERE user_id=? ORDER BY name COLLATE NOCASE", (uid,)):
            if ch["id"] not in titles_of:
                continue
            sug = matching.suggest(ch["name"], ch["grade"], roster) if roster else None
            state = "manual" if ch["full_name"] and not ch["pib_auto"] else ("auto" if ch["full_name"] else "todo")
            rows.append({"ch": ch, "titles": titles_of[ch["id"]], "sug": sug, "state": state})
        order = {"todo": 0, "auto": 1, "manual": 2}
        rows.sort(key=lambda r: (order[r["state"]], r["ch"]["name"].casefold()))
        return rows

    @app.get("/students/match", response_class=HTMLResponse)
    def match_page(request: Request, refresh: int = 0, msg: str = ""):
        conn = db()
        try:
            c = ctx(request, conn)
            uid = c.owner["id"]
            roster = matching.load_roster(conn, uid)
            error = ""
            if c.owner["sheet_id"] and (refresh or not roster):
                client = jobs.client_for(settings, c.owner)
                try:
                    if client is None:
                        raise google.TokenRevoked(401, "Немає доступу до Google — увійдіть ще раз")
                    roster = matching.read_roster(client, c.owner["sheet_id"], jobs.kyiv_now().date())
                    with tx(conn):
                        matching.save_roster(conn, uid, roster)
                except google.GoogleError as e:
                    error = f"Не вдалося прочитати таблицю: {e}"
            rows = _match_rows(conn, uid, roster)
            today = jobs.kyiv_now().date()
            history = load_lessons(conn, c.owner, today - timedelta(days=730), today + timedelta(days=62))
            confirmed = stats.confirmed_child_ids(conn, uid, history)
            from .titles import grade_from
            suspicious = [r for r in rows if r["state"] == "todo" and r["ch"]["id"] not in confirmed
                          and not (r["sug"] and r["sug"].candidates) and not grade_from(r["ch"]["name"])]
            sus_ids = {r["ch"]["id"] for r in suspicious}
            rows = [r for r in rows if r["ch"]["id"] not in sus_ids]
            return render(request, "match.html", c, rows=rows, roster=roster, error=error, msg=msg,
                          suspicious=suspicious,
                          todo=sum(1 for r in rows if r["state"] == "todo"),
                          auto=sum(1 for r in rows if r["state"] == "auto"))
        finally:
            conn.close()

    @app.post("/students/match")
    async def match_save(request: Request):
        form = await request.form()
        conn = db()
        try:
            c = ctx(request, conn)
            editable(c)
            uid = c.owner["id"]
            action = str(form.get("action", "save"))
            with tx(conn):
                changed = 0
                for ch in conn.execute("SELECT * FROM children WHERE user_id=?", (uid,)).fetchall():
                    key = f"pib_{ch['id']}"
                    if key not in form:
                        continue
                    typed = " ".join(str(form.get(f"pibx_{ch['id']}", "")).split())[:200]
                    pib = typed or " ".join(str(form.get(key, "")).split())[:200]
                    grade = " ".join(str(form.get(f"grade_{ch['id']}", ch["grade"])).split())[:10]
                    if pib != ch["full_name"] or grade != ch["grade"] or (pib and ch["pib_auto"]):
                        conn.execute("UPDATE children SET full_name=?, grade=?, pib_auto=0 WHERE id=?",
                                     (pib, grade, ch["id"]))
                        changed += 1
                msg = f"Збережено ({changed})"
                if action == "auto":
                    done = matching.apply_confident(conn, uid, matching.load_roster(conn, uid))
                    msg = f"Підібрано автоматично: {len(done)}. Перевірте позначені «авто»."
                elif action == "hide_selected":
                    ids = [int(x) for x in form.getlist("hide_ids") if str(x).isdigit()]
                    n = 0
                    for cid in ids:
                        n += conn.execute(
                            """UPDATE titles SET hidden=1 WHERE user_id=? AND id IN (
                                 SELECT tm.title_id FROM title_members tm WHERE tm.child_id=?
                                 AND (SELECT COUNT(*) FROM title_members x WHERE x.title_id=tm.title_id)=1)""",
                            (uid, cid)).rowcount
                    msg = f"Сховано назв: {n}. Вони більше не рахуються в ЗП і не пишуться в таблицю."
                elif action.startswith("hide:"):
                    cid = int(str(action)[5:])
                    # ховаємо назви, де ця «дитина» єдина (події, що не є уроками)
                    hidden = conn.execute(
                        """UPDATE titles SET hidden=1 WHERE user_id=? AND id IN (
                             SELECT tm.title_id FROM title_members tm WHERE tm.child_id=?
                             AND (SELECT COUNT(*) FROM title_members x WHERE x.title_id=tm.title_id)=1)""",
                        (uid, cid)).rowcount
                    msg = ("Сховано: це більше не рахується в ЗП і не пишеться в таблицю. Повернути можна в «Учні»."
                           if hidden else "Нічого не сховано: ця дитина є в груповому уроці")
        finally:
            conn.close()
        return RedirectResponse("/students/match?msg=" + _q(msg), status_code=303)

    @app.get("/students/child/{child_id}", response_class=HTMLResponse)
    def child_history(request: Request, child_id: int):
        conn = db()
        try:
            c = ctx(request, conn)
            ch = conn.execute("SELECT * FROM children WHERE id=? AND user_id=?", (child_id, c.owner["id"])).fetchone()
            if not ch:
                return HTMLResponse("Не знайдено", status_code=404)
            today = jobs.kyiv_now().date()
            lessons = load_lessons(conn, c.owner, today - timedelta(days=730), today + timedelta(days=62),
                                   include_hidden=True)
            items = []
            for l in reversed(lessons):
                for m in l.members:
                    if m.child_id == child_id:
                        items.append((l, m))
            return render(request, "child.html", c, child=ch, items=items)
        finally:
            conn.close()

    # --- місяць -------------------------------------------------------------------
    @app.get("/month", response_class=HTMLResponse)
    def month(request: Request, y: int = 0, m: int = 0):
        conn = db()
        try:
            c = ctx(request, conn)
            today = jobs.kyiv_now().date()
            y, m = (y, m) if 1 <= m <= 12 and y > 2000 else (today.year, today.month)
            start, end = month_bounds(y, m)
            lessons = load_lessons(conn, c.owner, start, end)
            rep = month_report(lessons, y, m)
            pay = stats.payroll(conn, c.owner, y, m, lessons)
            copy = {
                "title": f"{MONTHS[m - 1]} {y}",
                "teacher": c.owner["name"] or c.owner["email"],
                "total": rep.earned,
                "rows": [
                    {"child": ch.child_id, "name": ch.full_name or ch.name, "grade": ch.grade, "kind": p.label,
                     "dates": [d.day for d in sorted(p.dates)], "late": [d.day for d in sorted(p.late_dates)],
                     "hours": round(p.hours, 2), "amount": round(p.amount, 2)}
                    for ch in rep.children for p in ch.sorted_parts() if p.dates or p.late_dates
                ],
            }
            return render(request, "month.html", c, rep=rep, y=y, m=m, pay=pay, STATUS_LABELS=stats.STATUS_LABELS,
                          copy_json=json.dumps(copy, ensure_ascii=False).replace("</", "<\\/"),
                          prev=add_months(y, m, -1), nxt=add_months(y, m, 1))
        finally:
            conn.close()

    @app.get("/month/export")
    def month_export(request: Request, y: int, m: int, format: str = "csv"):
        conn = db()
        try:
            c = ctx(request, conn)
            start, end = month_bounds(y, m)
            rows = export_rows(load_lessons(conn, c.owner, start, end), y, m)
        finally:
            conn.close()
        name = f"oblik-{y}-{m:02d}"
        if format == "json":
            return Response(json.dumps(rows, ensure_ascii=False), media_type="application/json",
                            headers={"Content-Disposition": f'attachment; filename="{name}.json"'})
        buf = io.StringIO()
        w = csv.writer(buf, delimiter=";")
        w.writerow(["ПІБ", "Дата", "Тип", "Години"])
        for r in rows:
            w.writerow([r[0], r[1], r[2], fmt_hours(r[3])])
        return Response("﻿" + buf.getvalue(), media_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": f'attachment; filename="{name}.csv"'})

    # --- таблиця --------------------------------------------------------------------
    @app.get("/sheet", response_class=HTMLResponse)
    def sheet_page(request: Request, msg: str = ""):
        conn = db()
        try:
            c = ctx(request, conn)
            logs = conn.execute("SELECT * FROM sync_log WHERE user_id=? AND kind='sheet' ORDER BY id DESC LIMIT 10",
                                (c.owner["id"],)).fetchall()
            today = jobs.kyiv_now().date()
            months = [add_months(today.year, today.month, d) for d in (-1, 0, 1)]
            return render(request, "sheet.html", c, logs=[_report(r) for r in logs], months=months, msg=msg)
        finally:
            conn.close()

    @app.post("/sheet/update")
    async def sheet_update(request: Request):
        form = await request.form()
        conn = db()
        try:
            c = ctx(request, conn)
            if c.readonly and not c.is_admin:
                raise Forbidden()
            months = []
            for v in form.getlist("month"):
                y, _, m = str(v).partition("-")
                if y.isdigit() and m.isdigit():
                    months.append((int(y), int(m)))
            jobs.update_sheet(conn, settings, c.owner["id"], trigger="manual", months=months or None,
                              force=form.get("force") == "1")
        finally:
            conn.close()
        return RedirectResponse("/sheet", status_code=303)

    def _list_calendars(user: sqlite3.Row) -> tuple[list, list, set, str]:
        client = jobs.client_for(settings, user)
        if client is None:
            return [], [], set(), "Немає доступу до Google — увійдіть ще раз."
        try:
            school, other, suggested = cals_mod.classify(client.calendars(), user["name"] or "")
            return school, other, suggested, ""
        except google.GoogleError as e:
            return [], [], set(), str(e)

    def _chosen(form) -> list[dict]:
        ids = [str(x) for x in form.getlist("calendar_id") if str(x).strip()]
        return [{"id": i, "name": str(form.get("calendar_name_" + i, ""))[:200]} for i in dict.fromkeys(ids)]

    @app.get("/setup", response_class=HTMLResponse)
    def setup_page(request: Request, error: str = ""):
        conn = db()
        try:
            c = ctx(request, conn)
            c = Ctx(c.viewer, c.viewer, c.teachers)   # налаштовуємо лише себе
            school, other, suggested, err = _list_calendars(c.viewer)
            selected = {x["id"] for x in cals_mod.user_calendars(c.viewer)}
            return render(request, "setup.html", c, school=school, other=other, suggested=suggested,
                          selected=selected, error=error or err)
        finally:
            conn.close()

    @app.post("/setup")
    async def setup_save(request: Request):
        form = await request.form()
        conn = db()
        try:
            c = ctx(request, conn)
            chosen = _chosen(form)
            if not chosen:
                return RedirectResponse("/setup?error=" + _q("Виберіть хоча б один календар з уроками"), status_code=303)
            with tx(conn):
                cals_mod.save_user_calendars(conn, c.viewer["id"], chosen)
                sid = jobs.parse_sheet_id(str(form.get("sheet_url", "")))
                if sid:
                    conn.execute("UPDATE users SET sheet_id=? WHERE id=?", (sid, c.viewer["id"]))
            request.session["as_uid"] = c.viewer["id"]
        finally:
            conn.close()
        return RedirectResponse("/", status_code=303)

    # --- налаштування ---------------------------------------------------------------
    @app.get("/settings", response_class=HTMLResponse)
    def settings_page(request: Request, warn: str = "", msg: str = ""):
        conn = db()
        try:
            c = ctx(request, conn)
            school, other, suggested, cal_error = ([], [], set(), "") if c.readonly else _list_calendars(c.owner)
            chosen = cals_mod.user_calendars(c.owner)
            return render(request, "settings.html", c, school=school, other=other, suggested=suggested,
                          chosen=chosen, selected={x["id"] for x in chosen}, cal_error=cal_error, warn=warn, msg=msg)
        finally:
            conn.close()

    @app.post("/settings")
    async def settings_save(request: Request):
        form = await request.form()
        conn = db()
        try:
            c = ctx(request, conn)
            if c.readonly and not c.is_admin:
                raise Forbidden()
            uid = c.owner["id"]
            action = form.get("action")
            msg = "Збережено"
            with tx(conn):
                if action == "calendar":
                    if c.readonly:
                        raise Forbidden("Календарі вибирає сам вчитель")
                    cals_mod.save_user_calendars(conn, uid, _chosen(form))
                elif action == "sheet_link":
                    sid = jobs.parse_sheet_id(str(form.get("sheet_url", "")))
                    if not sid:
                        msg = "Не схоже на посилання на Google Таблицю"
                    else:
                        conn.execute("UPDATE users SET sheet_id=? WHERE id=?", (sid, uid))
                elif action == "sheet_unlink":
                    conn.execute("UPDATE users SET sheet_id=NULL WHERE id=?", (uid,))
            if action == "sheet_create":
                try:
                    jobs.create_spreadsheet(conn, settings, c.owner)
                    jobs.update_sheet(conn, settings, uid, trigger="manual")
                    msg = "Таблицю створено у вашому Google Диску"
                except google.GoogleError as e:
                    msg = f"Не вдалося створити таблицю: {e}"
            if action == "calendar" and form.get("calendar_id"):
                try:
                    jobs.refresh_calendar(conn, settings, conn.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone())
                except (google.GoogleError, ValueError) as e:
                    msg = f"Календар збережено, але не синхронізовано: {e}"
        finally:
            conn.close()
        return RedirectResponse("/settings?msg=" + _q(msg), status_code=303)

    # --- адміністрування ------------------------------------------------------------
    def require_admin(request: Request, conn: sqlite3.Connection) -> Ctx:
        c = ctx(request, conn)
        if not c.is_admin:
            raise Forbidden()
        return c

    def _ym(y: int, m: int) -> tuple[int, int]:
        today = jobs.kyiv_now().date()
        return (y, m) if 1 <= m <= 12 and y > 2000 else (today.year, today.month)

    @app.get("/admin", response_class=HTMLResponse)
    def admin(request: Request, y: int = 0, m: int = 0, msg: str = ""):
        conn = db()
        try:
            c = require_admin(request, conn)
            y, m = _ym(y, m)
            st = stats.school_stats(conn, y, m, jobs.kyiv_now())
            last_sync = {
                r["user_id"]: _report(r) for r in conn.execute(
                    "SELECT * FROM sync_log WHERE id IN (SELECT MAX(id) FROM sync_log WHERE kind='sheet' GROUP BY user_id)")
            }
            return render(request, "admin.html", c, st=st, y=y, m=m, msg=msg, last_sync=last_sync,
                          prev=add_months(y, m, -1), nxt=add_months(y, m, 1), HEAT_HOURS=stats.HEAT_HOURS,
                          STATUS_LABELS=stats.STATUS_LABELS)
        finally:
            conn.close()

    @app.get("/admin/teacher/{uid}", response_class=HTMLResponse)
    def admin_teacher(request: Request, uid: int, y: int = 0, m: int = 0, msg: str = ""):
        conn = db()
        try:
            c = require_admin(request, conn)
            u = conn.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
            if not u:
                return HTMLResponse("Не знайдено", status_code=404)
            y, m = _ym(y, m)
            months = [add_months(y, m, -i) for i in range(0, 6)]
            pays = [(ym, stats.payroll(conn, u, *ym)) for ym in months]
            details = stats.read_details(settings.secret_key, u)
            titles = conn.execute(
                "SELECT * FROM titles WHERE user_id=? AND alias_of IS NULL AND hidden=0 ORDER BY title COLLATE NOCASE",
                (uid,)).fetchall()
            return render(request, "admin_teacher.html", c, u=u, y=y, m=m, pays=pays, details=details,
                          DETAIL_FIELDS=stats.DETAIL_FIELDS, STATUS_LABELS=stats.STATUS_LABELS, msg=msg,
                          titles=titles, today_iso=jobs.kyiv_now().date().isoformat())
        finally:
            conn.close()

    @app.get("/admin/access", response_class=HTMLResponse)
    def admin_access(request: Request, msg: str = ""):
        conn = db()
        try:
            c = require_admin(request, conn)
            allow = conn.execute("SELECT * FROM allowlist ORDER BY email").fetchall()
            return render(request, "admin_access.html", c, allow=allow, msg=msg,
                          env_admins=sorted(settings.admin_emails))
        finally:
            conn.close()

    @app.post("/admin")
    async def admin_save(request: Request):
        form = await request.form()
        conn = db()
        back = str(form.get("back", "/admin"))
        if not back.startswith("/admin"):
            back = "/admin"
        try:
            c = require_admin(request, conn)
            action = form.get("action")
            email = str(form.get("email", "")).strip().lower()
            uid = int(form.get("user_id", 0) or 0)
            msg = "Збережено"
            with tx(conn):
                if action == "allow" and "@" in email:
                    role = "admin" if form.get("role") == "admin" else "tutor"
                    conn.execute("INSERT INTO allowlist(email, role, added_by) VALUES (?,?,?) "
                                 "ON CONFLICT(email) DO UPDATE SET role=excluded.role", (email, role, c.viewer["email"]))
                    conn.execute("UPDATE users SET role=? WHERE email=?", (role, email))
                elif action == "remove":
                    if email in settings.admin_emails:
                        msg = "Цього адміністратора задано в .env на сервері"
                    else:
                        conn.execute("DELETE FROM allowlist WHERE email=?", (email,))
                        conn.execute("UPDATE users SET role='tutor' WHERE email=?", (email,))
                elif action == "rates":
                    ri, rg, sh = _num(form.get("rate_ind")), _num(form.get("rate_grp")), _num(form.get("share_pct"))
                    if ri is None or rg is None or sh is None or sh >= 100:
                        msg = "Перевірте числа: ставки ≥ 0, частка школи від 0 до 99%"
                    else:
                        conn.execute("UPDATE users SET rate_ind=?, rate_grp=?, share_pct=? WHERE id=?", (ri, rg, sh, uid))
                elif action == "details":
                    data = {k: str(form.get(k, "")) for k, _ in stats.DETAIL_FIELDS}
                    conn.execute("UPDATE users SET payout_details=? WHERE id=?",
                                 (stats.write_details(settings.secret_key, data), uid))
                elif action == "payout":
                    amount = _num(form.get("amount"))
                    ys, _, ms = str(form.get("ym", "")).partition("-")
                    py, pm = (int(ys), int(ms)) if ys.isdigit() and ms.isdigit() else (0, 0)
                    paid_on = _parse_date(str(form.get("paid_on", "")))
                    if not amount or not paid_on or not (1 <= pm <= 12):
                        msg = "Вкажіть суму, дату і місяць"
                    else:
                        conn.execute(
                            "INSERT INTO payouts(user_id, year, month, amount, paid_on, method, note, created_by) "
                            "VALUES (?,?,?,?,?,?,?,?)",
                            (uid, py, pm, amount, paid_on.isoformat(), str(form.get("method", ""))[:40],
                             str(form.get("note", ""))[:300], c.viewer["email"]))
                        msg = "Виплату записано"
                elif action == "payout_delete":
                    conn.execute("DELETE FROM payouts WHERE id=? AND user_id=?", (int(form.get("payout_id", 0)), uid))
                    msg = "Виплату видалено"
        finally:
            conn.close()
        sep = "&" if "?" in back else "?"
        return RedirectResponse(back + sep + "msg=" + _q(msg), status_code=303)

    @app.post("/api/admin/title-price")
    async def admin_title_price(request: Request):
        body = await request.json()
        conn = db()
        try:
            require_admin(request, conn)
            t = conn.execute("SELECT id FROM titles WHERE id=? AND user_id=?",
                             (int(body.get("title_id", 0)), int(body.get("user_id", 0)))).fetchone()
            if not t:
                return JSONResponse({"error": "Не знайдено"}, status_code=404)
            with tx(conn):
                conn.execute("UPDATE titles SET price=? WHERE id=?", (_num(body.get("price")), t["id"]))
            return {"ok": True}
        finally:
            conn.close()

    @app.post("/admin/view")
    async def admin_view(request: Request):
        form = await request.form()
        conn = db()
        try:
            c = ctx(request, conn)
            if not c.is_admin:
                raise Forbidden()
            uid = int(form.get("user_id", 0) or 0)
            # явний вибір «свого» журналу теж запам'ятовуємо, щоб не спрацював автовибір вчителя
            request.session["as_uid"] = uid if uid else c.viewer["id"]
        finally:
            conn.close()
        nxt = str(form.get("next", "/"))
        if not nxt.startswith("/") or nxt.startswith("//") or "\\" in nxt:   # браузер читає «/\evil.com» як «//evil.com»
            nxt = "/"
        return RedirectResponse(nxt, status_code=303)

    @app.get("/healthz")
    def healthz():
        return {"ok": True}

    @app.get("/sw.js")
    def service_worker():
        # з кореня сайту, щоб service worker керував усіма сторінками
        return Response((HERE / "static" / "sw.js").read_text(encoding="utf-8"),
                        media_type="application/javascript",
                        headers={"Cache-Control": "no-cache", "Service-Worker-Allowed": "/"})

    @app.get("/privacy", response_class=HTMLResponse)
    def privacy(request: Request):
        # публічна сторінка: Google вимагає її для публікації OAuth-застосунку
        return render(request, "privacy.html", None, contact_email=settings.contact_email)

    @app.get("/offline", response_class=HTMLResponse)
    def offline(request: Request):
        return render(request, "offline.html", None)

    if settings.demo:
        from . import demo

        @app.get("/demo/login")
        def demo_login(request: Request, who: str = "tutor"):
            email = demo.ADMIN_EMAIL if who == "admin" else demo.TUTOR_EMAIL
            conn = db()
            try:
                user = conn.execute("SELECT id FROM users WHERE email=?", (email,)).fetchone()
            finally:
                conn.close()
            request.session.clear()
            request.session["uid"] = user["id"]
            return RedirectResponse("/", status_code=303)

        @app.get("/demo/sheet", response_class=HTMLResponse)
        def demo_sheet(request: Request, tab: str = ""):
            conn = db()
            try:
                c = ctx(request, conn)
            finally:
                conn.close()
            tabs = sorted(demo.FAKE.tabs.values(), key=lambda t: t["index"])
            current = next((t for t in tabs if t["title"] == tab), None) or tabs[-1]
            cells = current["cells"]
            nrows = max((r for r, _ in cells), default=0) + 1
            ncols = min(max((col for _, col in cells), default=0) + 1, 77)
            grid = [[_demo_cell(cells.get((r, col), {}), r) for col in range(ncols)] for r in range(nrows)]
            from .sheets import col_letter
            return render(request, "demo_sheet.html", c, tabs=tabs, current=current, grid=grid,
                          letters=[col_letter(i) for i in range(ncols)])

    return app


# --- дрібниці ---------------------------------------------------------------------

def _plural(n: int, one: str, few: str, many: str) -> str:
    """Українська множина: 1 дитина, 2 дитини, 5 дітей."""
    n = abs(int(n))
    if n % 10 == 1 and n % 100 != 11:
        return one
    if n % 10 in (2, 3, 4) and n % 100 not in (12, 13, 14):
        return few
    return many


def _parse_date(s: str) -> date | None:
    try:
        return date.fromisoformat(s)
    except ValueError:
        return None


def _num(v) -> float | None:
    if v is None:
        return None
    s = str(v).strip().replace(",", ".").replace(" ", "")
    if not s:
        return None
    try:
        x = float(s)
    except ValueError:
        return None
    return x if x >= 0 else None


def _q(s: str) -> str:
    from urllib.parse import quote
    return quote(s)


def _report(row: sqlite3.Row | None) -> dict | None:
    if row is None:
        return None
    data = json.loads(row["summary"])
    data["ok"] = bool(row["ok"])
    data["created_at"] = row["created_at"]
    data["trigger"] = row["trigger"]
    return data


def _demo_cell(cell: dict, row: int) -> dict:
    v = cell.get("v")
    text = ""
    if cell.get("f"):
        text = "ƒ"
    elif isinstance(v, (int, float)) and not isinstance(v, bool):
        if cell.get("nf") == "DATE" or (row == 1 and v > 30000):
            from .sheets import serial_to_date
            d = serial_to_date(v)
            text = f"{d:%d.%m}, {WEEKDAYS[d.weekday()].lower()}"
        else:
            text = fmt_hours(float(v))
    elif v is not None:
        text = str(v)
    return {"text": text, "italic": cell.get("italic", False), "formula": bool(cell.get("f")),
            "bg": cell.get("bg")}


def _lesson_json(l) -> dict:
    prev = l.prev
    return {
        "event_id": l.event_id, "title": l.title, "status": l.status, "cancelled_by": l.cancelled_by,
        "late": l.late, "trial": l.trial, "topic": l.topic, "note": l.note, "group": l.is_group,
        "homework": l.homework, "next_plan": l.next_plan, "format": l.format_override or "",
        "time": f"{l.start:%H:%M}–{l.end:%H:%M}", "date": f"{l.start:%d.%m}",
        "members": [{"id": m.child_id, "name": m.name, "absent": m.absent, "absent_late": m.absent_late}
                    for m in l.members],
        "prev": {"date": f"{prev.start:%d.%m}", "topic": prev.topic, "homework": prev.homework,
                 "next_plan": prev.next_plan} if prev else None,
    }
