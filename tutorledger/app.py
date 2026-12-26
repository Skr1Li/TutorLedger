"""The «Журнал уроків» web app."""
from __future__ import annotations

import csv
import html
import io
import json
import logging
import re
import secrets
import sqlite3
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlparse

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.gzip import GZipMiddleware
from starlette.middleware.sessions import SessionMiddleware

from . import calendars as cals_mod
from . import contacts, crypto, google, jobs, matching, payments, rates, school, sessions, stats
from . import lessons as lesson_ops
from .config import DEFAULT_RATE_GRP, DEFAULT_RATE_IND, KYIV, Settings, load_settings
from .db import connect, init_db, keep_wal, tx
from .ledger import (
    CANCELLED_BY, FORMATS, MONTHS, MONTHS_GEN, PALETTE, WEEKDAYS, add_months, attach_previous, canonical_title_id,
    KEEP, find_or_create_child, fmt_hours, fmt_money, is_orphan, load_lessons, merge_children, subject_exists,
    teacher_subjects, fmt_span, free_windows, overlaps,
    merge_titles, month_bounds, month_report, export_rows, save_mark, week_start, _parse_utc,
)

log = logging.getLogger("tutorledger")
HERE = Path(__file__).parent
CAL_STALE = timedelta(minutes=10)
LOG_SHOWN = 5     # sheet update history: shown right away
LOG_LIMIT = 50    # …and the most that opens behind the button


class NeedLogin(Exception):
    pass


class Forbidden(Exception):
    pass


class BadRequest(Exception):
    pass


LOGIN_ERRORS = {"denied", "denied_google", "cancelled", "state", "google", "email"}
MAX_BODY = 1_000_000   # bytes; the biggest real form (match page of a large teacher) is a few KB


class _TooLarge(Exception):
    pass


class BodyLimit:
    """Refuses request bodies over `limit` before anything reads them: a single huge POST must not fill the
    server's memory (Starlette reads a JSON or form body whole). A declared size over the limit gets 413 at
    once; a chunked body without a size is cut off when it passes the limit."""

    def __init__(self, app, limit: int):
        self.app, self.limit = app, limit

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        size = dict(scope["headers"]).get(b"content-length")
        if size is not None and (not size.isdigit() or int(size) > self.limit):
            await JSONResponse({"error": "Завеликий запит"}, status_code=413)(scope, receive, send)
            return
        seen = 0

        async def limited():
            nonlocal seen
            message = await receive()
            if message["type"] == "http.request":
                seen += len(message.get("body", b""))
                if seen > self.limit:
                    raise _TooLarge()
            return message

        await self.app(scope, limited, send)


access_log = logging.getLogger("tutorledger.access")
ACCESS_SKIP = ("/static/", "/healthz", "/sw.js")   # assets and health checks: many, and say nothing


class AccessLog:
    """One log line per request: client IP, method, path, status, time in ms.

    The path is logged WITHOUT the query string: /auth/callback carries Google's one-time sign-in code there (that
    is why uvicorn's own access log stays off). Behind Tailscale Funnel the IP is the visitor's, from
    X-Forwarded-For — uvicorn trusts that header only from the proxy (FORWARDED_ALLOW_IPS). Off while the server ran
    from a flash drive; turned on, with IPs, on the SSD (2026-12-06). Docker keeps the log within the limits in
    docker-compose.yml."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        raw = scope.get("raw_path") or scope["path"].encode("utf-8")
        path = raw.split(b"?", 1)[0].decode("ascii", "replace")[:200]   # percent-encoded: no spaces or newlines
        if path.startswith(ACCESS_SKIP):
            return await self.app(scope, receive, send)
        start, status = time.perf_counter(), 500   # 500 stays if the app raises before answering

        async def send_status(message):
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
            await send(message)

        try:
            await self.app(scope, receive, send_status)
        finally:
            client = (scope.get("client") or ("-",))[0]
            access_log.info("%s %s %s %s %.0f ms", client, scope["method"], path, status,
                            (time.perf_counter() - start) * 1000)


@dataclass
class Ctx:
    viewer: sqlite3.Row
    owner: sqlite3.Row
    teachers: list = field(default_factory=list)   # for the journal switcher (admins only)
    session_id: int = 0                           # current session (device) of whoever is signed in

    @property
    def readonly(self) -> bool:
        return self.viewer["id"] != self.owner["id"]

    @property
    def is_admin(self) -> bool:
        return self.viewer["role"] == "admin"

    @property
    def can_edit(self) -> bool:
        """Your own journal — always; someone else's — admins only (everything except choosing the teacher's calendars)."""
        return not self.readonly or self.is_admin


def user_agent(request: Request) -> str:
    """User-Agent for the sessions list, with the iPad hint from app.js (see sessions.with_device_hint)."""
    return sessions.with_device_hint(request.headers.get("user-agent", ""), request.cookies.get("tl_ipad"))


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or load_settings()
    if not settings.secret_key:
        raise RuntimeError("SECRET_KEY не задано (.env)")
    init_db(settings.db_path)
    app = FastAPI(title="Журнал уроків", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.settings = settings
    app.state.wal_keeper = keep_wal(settings.db_path)
    app.add_middleware(
        SessionMiddleware, secret_key=settings.secret_key, session_cookie="tl_session",
        max_age=60 * 60 * 24 * 60, same_site="lax", https_only=settings.base_url.startswith("https"),
    )
    # Pages and assets go out compressed: the students page is ~240 KB of HTML, ~10× less gzipped,
    # which matters on phones and on the slow server uplink behind Tailscale Funnel.
    app.add_middleware(GZipMiddleware, minimum_size=1024)
    app.add_middleware(BodyLimit, limit=MAX_BODY)
    app.add_middleware(AccessLog)   # added last = outermost: also sees the 413s and the time of everything inside
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
    templates = Jinja2Templates(directory=HERE / "templates")
    # On the production server templates are read once: otherwise during an update a new template
    # could be picked up before the new code (this happened with the plural filter).
    templates.env.auto_reload = settings.demo
    templates.env.filters["hours"] = fmt_hours
    templates.env.filters["span"] = fmt_span

    templates.env.filters["money"] = fmt_money
    templates.env.filters["mask"] = stats.mask
    templates.env.filters["plural"] = _plural
    templates.env.filters["initials"] = _initials
    templates.env.filters["avatar_color"] = _avatar_color
    templates.env.filters["dmy"] = _dmy
    templates.env.globals.update(MONTHS=MONTHS, MONTHS_GEN=MONTHS_GEN, WEEKDAYS=WEEKDAYS,
                                 CANCELLED_BY=CANCELLED_BY, PALETTE=PALETTE, DEMO=settings.demo,
                                 FORMATS=FORMATS)
    base_origin = "{0.scheme}://{0.netloc}".format(urlparse(settings.base_url))
    hsts = settings.base_url.startswith("https://")

    def db() -> sqlite3.Connection:
        return connect(settings.db_path)

    # --- service -------------------------------------------------------------------
    @app.middleware("http")
    async def same_origin(request: Request, call_next):
        # Second line of CSRF defence (the first is the SameSite=Lax cookie): POST only from our own origin.
        if request.method == "POST":
            origin = request.headers.get("origin")
            if origin and origin != base_origin:
                return JSONResponse({"error": "Невірне джерело запиту"}, status_code=403)
        # Scripts run only from our own files or with this response's nonce (render() puts it on every inline
        # <script>): even if some text ever slipped through unescaped, an injected script would not run.
        # Inline event handlers (onclick=…) are not allowed at all — that behaviour lives in app.js.
        nonce = secrets.token_urlsafe(16)
        request.state.csp_nonce = nonce
        response = await call_next(request)
        h = response.headers
        h.setdefault("X-Content-Type-Options", "nosniff")
        h.setdefault("X-Frame-Options", "DENY")
        h.setdefault("Referrer-Policy", "same-origin")
        h.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        h.setdefault("Content-Security-Policy",
                     f"script-src 'self' 'nonce-{nonce}'; frame-ancestors 'none'; base-uri 'self'; "
                     "form-action 'self'; object-src 'none'")
        if hsts:
            h.setdefault("Strict-Transport-Security", "max-age=31536000")
        return response

    @app.exception_handler(NeedLogin)
    async def _need_login(request: Request, exc: NeedLogin):
        if request.url.path.startswith("/api/"):
            return JSONResponse({"error": "Потрібно увійти"}, status_code=401)
        return RedirectResponse("/login", status_code=303)

    @app.exception_handler(sqlite3.OperationalError)
    async def _db_busy(request: Request, exc: sqlite3.OperationalError):
        """The database is held by a long write (slow disk): a clear page instead of «Internal Server Error»."""
        if "locked" not in str(exc) and "busy" not in str(exc):
            raise exc
        log.warning("database busy on %s %s", request.method, request.url.path)
        if request.url.path.startswith("/api/"):
            return JSONResponse({"error": "Сервер зараз зайнятий — спробуйте ще раз за хвилину"}, status_code=503,
                                headers={"Retry-After": "5"})
        mode = ("login" if request.url.path.startswith("/auth/") else "post" if request.method == "POST" else "get")
        resp = render(request, "busy.html", None, mode=mode, signed_in=bool(request.session.get("uid")))
        resp.status_code = 503
        resp.headers["Retry-After"] = "5"
        return resp

    @app.exception_handler(Forbidden)
    async def _forbidden(request: Request, exc: Forbidden):
        msg = str(exc) or "Недостатньо прав"
        if request.url.path.startswith("/api/"):
            return JSONResponse({"error": msg}, status_code=403)
        return HTMLResponse(f"<p>{html.escape(msg)}</p><p><a href='/'>На головну</a></p>", status_code=403)

    @app.exception_handler(BadRequest)
    async def _bad_request(request: Request, exc: BadRequest):
        msg = str(exc) or "Невірний запит"
        if request.url.path.startswith("/api/"):
            return JSONResponse({"error": msg}, status_code=400)
        return HTMLResponse(f"<p>{html.escape(msg)}</p><p><a href='/'>На головну</a></p>", status_code=400)

    @app.exception_handler(_TooLarge)
    async def _too_large(request: Request, exc: _TooLarge):
        return JSONResponse({"error": "Завеликий запит"}, status_code=413)

    @app.exception_handler(OverflowError)
    async def _overflow(request: Request, exc: OverflowError):
        # an id too big for SQLite (/students/child/99999999999999999999) cannot exist
        if request.url.path.startswith("/api/"):
            return JSONResponse({"error": "Не знайдено"}, status_code=404)
        return HTMLResponse("<p>Не знайдено</p><p><a href='/'>На головну</a></p>", status_code=404)

    def ctx(request: Request, conn: sqlite3.Connection) -> Ctx:
        uid = request.session.get("uid")
        if not uid:
            if request.cookies.get("tl_session"):
                # there is a cookie, but Starlette rejected it: wrong signature (SECRET_KEY changed) or 60 days have passed
                log.info("session cookie rejected on %s", request.url.path)
            raise NeedLogin()
        viewer = conn.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
        if viewer is None or not _allowed(conn, viewer["email"]):
            log.info("session dropped: user %s missing or not allowed", uid)
            request.session.clear()
            raise NeedLogin()
        ua = user_agent(request)
        token = request.session.get("sid")
        if token:
            cur, touched = sessions.check(conn, uid, token, ua)
            if cur is None:
                log.info("session ended for user %s (signed out from another device)", uid)
                request.session.clear()
                raise NeedLogin()
            session_id = cur["id"]
            if touched:
                # Starlette rewrites the cookie only when the session changes — this way the 60 days count from the last visit
                request.session["seen"] = int(datetime.now(timezone.utc).timestamp())
        else:
            # a cookie from before sessions existed: don't sign the person out, create a session for them
            try:
                token = sessions.start(conn, uid, ua)
            except sqlite3.OperationalError:
                token = None   # database busy — try again on the next request
            session_id = 0
            if token:
                request.session["sid"] = token
                session_id = sessions.check(conn, uid, token, ua)[0]["id"]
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
                # an admin without lessons of their own sees the first teacher's journal right away
                owner = next((t for t in teachers if t["calendar_id"]), teachers[0])
        return Ctx(viewer, owner, teachers, session_id)

    def editable(c: Ctx) -> None:
        if not c.can_edit:
            raise Forbidden("Перегляд чужого журналу — лише читання")

    def _allowed(conn: sqlite3.Connection, email: str) -> bool:
        email = email.lower()
        if email in settings.admin_emails:
            return True
        return conn.execute("SELECT 1 FROM allowlist WHERE email=?", (email,)).fetchone() is not None

    notice_file = settings.data_dir / "notice.txt"

    def current_notice() -> str:
        """data/notice.txt — written by deploy/update.sh for the time of an update, shown on every page."""
        try:
            return notice_file.read_text(encoding="utf-8").strip()[:500]
        except OSError:
            return ""

    def render(request: Request, name: str, c: Ctx | None, **kw) -> HTMLResponse:
        if "msg" not in kw:
            kw["msg"] = _pop_flash(request)
        return templates.TemplateResponse(request, name, {"c": c, "today": jobs.kyiv_now().date(),
                                                          "notice": current_notice(), "night_off": settings.night_off,
                                                          "csp_nonce": getattr(request.state, "csp_nonce", ""), **kw})

    def maybe_refresh_calendar(conn: sqlite3.Connection, c: Ctx, force: bool = False) -> str | None:
        user = c.owner
        if not user["calendar_id"]:
            return None
        last = user["last_cal_sync"]
        if not force and last:
            # last_cal_sync is written by SQLite datetime('now') — UTC without a zone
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

    # --- sign-in -------------------------------------------------------------------
    @app.get("/login", response_class=HTMLResponse)
    def login(request: Request, error: str = ""):
        # only our own codes are shown: a link must not be able to put its own words on the sign-in page
        error = error if error in LOGIN_ERRORS else ("other" if error else "")
        return render(request, "login.html", None, error=error,
                      google_ready=bool(settings.google_client_id and settings.google_client_secret),
                      in_app=sessions.in_app_browser(request.headers.get("user-agent", "")))

    @app.get("/auth/start")
    def auth_start(request: Request):
        state = secrets.token_urlsafe(24)
        request.session["oauth_state"] = state
        return RedirectResponse(google.auth_url(settings.google_client_id, settings.redirect_uri, state), status_code=303)

    @app.get("/auth/callback")
    def auth_callback(request: Request, code: str = "", state: str = "", error: str = ""):
        if error or not code:
            return RedirectResponse("/login?error=" + ("denied_google" if error == "access_denied" else "cancelled"),
                                    status_code=303)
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
            # one transaction for everything: one commit (one fsync) instead of several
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
                token = sessions.start(conn, user["id"], user_agent(request), replaces=request.session.get("sid"))
        finally:
            conn.close()
        log.info("login: user %s", user["id"])
        request.session.clear()
        request.session["uid"] = user["id"]
        request.session["sid"] = token
        if missing:
            return RedirectResponse("/settings?warn=scopes", status_code=303)
        if user["calendar_id"] or user["role"] == "admin":
            return RedirectResponse("/", status_code=303)
        return RedirectResponse("/setup", status_code=303)

    @app.post("/logout")
    def logout(request: Request):
        token = request.session.get("sid")
        if token:
            conn = db()
            try:
                sessions.end_token(conn, token)
            finally:
                conn.close()
        request.session.clear()
        return RedirectResponse("/login", status_code=303)

    # --- devices (sign-in sessions) ------------------------------------------------------
    @app.get("/sessions", response_class=HTMLResponse)
    def sessions_page(request: Request):
        conn = db()
        try:
            c = ctx(request, conn)
            items = sessions.devices(conn, c.viewer["id"], c.session_id)
        finally:
            conn.close()
        return render(request, "sessions.html", c, items=items, when=sessions.when)

    @app.post("/sessions/end")
    async def sessions_end(request: Request):
        form = await request.form()
        conn = db()
        try:
            c = ctx(request, conn)
            raw = str(form.get("id", ""))
            if raw == "others":
                n = sessions.end_others(conn, c.viewer["id"], c.session_id)
                msg = f"Завершено сеансів: {n}" if n else "Інших сеансів немає"
            elif raw.isdigit() and int(raw) != c.session_id:
                msg = "Сеанс завершено" if sessions.end(conn, c.viewer["id"], int(raw)) else "Сеанс уже завершено"
            else:
                msg = "Щоб вийти на цьому пристрої, натисніть «Вийти» вгорі"
        finally:
            conn.close()
        return _flash(request, "/sessions", msg)

    # --- schedule ------------------------------------------------------------------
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
            # the top block lists the whole day (phones: no scrolling to today); the next lesson opens its prep box
            nxt = next((l for l in todays if l.end > now and l.status != "cancelled"), None)
            last_report = conn.execute(
                "SELECT * FROM sync_log WHERE user_id=? AND kind='sheet' ORDER BY id DESC LIMIT 1", (c.owner["id"],)
            ).fetchone()
            book = _contact_book(conn, c.owner["id"], (m.child_id for l in lessons + todays for m in l.members))
            windows = free_windows(lessons) | free_windows(todays)   # today's cards are on the page twice
            return render(request, "schedule.html", c, view=view, days=days, label=label, book=book,
                          subjects=teacher_subjects(conn, c.owner["id"]),
                          kids=_journal_kids(conn, c.owner["id"]) if c.can_edit else [],
                          move_to=_other_teachers(conn, c.owner["id"]) if c.is_admin else [],
                          all_teachers=_other_teachers(conn, 0) if c.is_admin else [],
                          prev_d=prev_d, next_d=next_d, todays=todays, next_id=nxt.event_id if nxt else None,
                          warning=warning, now=now, windows=windows,
                          overlaps=overlaps(lessons) | overlaps(todays),
                          anchor=anchor, last_report=_report(last_report),
                          lessons_json=json.dumps({l.event_id: _lesson_json(l) for l in lessons + todays},
                                                  ensure_ascii=False).replace("</", "<\\/"))
        finally:
            conn.close()

    # --- lessons without the calendar, handing lessons and children over (lessons.py) ----------------------
    def _journal_kids(conn: sqlite3.Connection, uid: int) -> list[sqlite3.Row]:
        """The journal's children for the «+ Урок» form: the ones in a visible title or linked to a school student
        (not the people of a hidden non-lesson title, not the ones taken off «Учні» into the archive), in the
        Ukrainian alphabet."""
        rows = conn.execute(
            """SELECT c.id, c.name, c.full_name, c.grade FROM children c WHERE c.user_id=? AND c.archived=''
                 AND (c.student_id IS NOT NULL OR EXISTS (SELECT 1 FROM title_members tm JOIN titles t ON t.id=tm.title_id
                            WHERE tm.child_id=c.id AND t.hidden=0))""", (uid,)).fetchall()
        return sorted(rows, key=lambda r: _uk_key(r["name"]))

    def _other_teachers(conn: sqlite3.Connection, uid: int) -> list[sqlite3.Row]:
        return conn.execute("SELECT * FROM users WHERE id<>? AND (role='tutor' OR calendar_id IS NOT NULL) "
                            "ORDER BY name COLLATE NOCASE, email", (uid,)).fetchall()

    def _back(form, default: str = "/") -> str:
        nxt = str(form.get("next", "") or default)
        return nxt if nxt.startswith("/") and not nxt.startswith("//") and "\\" not in nxt else default

    def _start_of(form) -> datetime | None:
        """The «Дата» and «Час» fields of a lesson form as Kyiv time; None when they are missing or wrong."""
        day = _parse_date(str(form.get("date", "")))
        tm = re.fullmatch(r"(\d{1,2}):(\d{2})", str(form.get("time", "")))
        if not day or not tm or int(tm[1]) > 23 or int(tm[2]) > 59:
            return None
        return datetime(day.year, day.month, day.day, int(tm[1]), int(tm[2]), tzinfo=KYIV)

    @app.post("/lessons/add")
    async def lessons_add(request: Request):
        form = await request.form()
        conn = db()
        try:
            c = ctx(request, conn)
            editable(c)
            start = _start_of(form)
            if start is None:
                return _flash(request, "/?add=1", "Вкажіть дату й час уроку")
            until = None
            if form.get("weekly"):
                until = _parse_date(str(form.get("until", "")))
                if not until:
                    return _flash(request, "/?add=1", "Вкажіть, до якої дати повторювати урок")
            try:
                minutes = _int(form.get("minutes") or 60)
                with tx(conn):
                    ids = lesson_ops.add_lessons(
                        conn, c.owner["id"], [_int(v) for v in form.getlist("child")],
                        str(form.get("new", ""))[:500].split(","), start, minutes, until, c.viewer["email"])
            except lesson_ops.LessonError as e:
                return _flash(request, "/?add=1", str(e))
            clash = lesson_ops.clash_text(
                lesson_ops.clashes(conn, c.owner, lesson_ops.weekly(start, until), minutes, set(ids)))
        finally:
            conn.close()
        n = len(ids)
        msg = "Урок додано" if n == 1 else f"Додано {n} {_plural(n, 'урок', 'уроки', 'уроків')} — щотижня до {until:%d.%m}"
        return _flash(request, f"/?d={start.date().isoformat()}", f"{msg}. {clash}" if clash else msg)

    @app.post("/lessons/reschedule")
    async def lessons_reschedule(request: Request):
        form = await request.form()
        conn = db()
        try:
            c = ctx(request, conn)
            editable(c)
            start = _start_of(form)
            if start is None:
                return _flash(request, _back(form), "Вкажіть нову дату й час уроку")
            try:
                minutes = _int(form.get("minutes") or 60)
                with tx(conn):
                    moved = lesson_ops.reschedule(conn, c.owner["id"], str(form.get("event_id", ""))[:200], start,
                                                  minutes, following=bool(form.get("following")))
            except lesson_ops.LessonError as e:
                return _flash(request, _back(form), str(e))
            clash = lesson_ops.clash_text(lesson_ops.clashes(conn, c.owner, [s for _, s in moved], minutes,
                                                             {i for i, _ in moved}))
        finally:
            conn.close()
        n, when = len(moved), f"{WEEKDAYS[start.weekday()]}, {start:%d.%m} о {start:%H:%M}"
        msg = f"Урок перенесено: {when}" if n == 1 else f"Перенесено {n} {_plural(n, 'урок', 'уроки', 'уроків')}, перший: {when}"
        return _flash(request, f"/?d={start.date().isoformat()}", f"{msg}. {clash}" if clash else msg)

    @app.post("/api/lessons/clash")
    async def api_lessons_clash(request: Request):
        """Does the time in the form overlap other lessons? Only a warning under the fields; saving is never blocked.
        `one` — this lesson (and its weekly repeats in «+ Урок»), `rest` — the later ones of a series being moved."""
        conn = db()
        try:
            c = ctx(request, conn)
            editable(c)
            body = await _json_body(request)
            start, minutes = _start_of(body), _int(body.get("minutes") or 60)
            if start is None or not 15 <= minutes <= lesson_ops.MAX_MINUTES:
                return {"one": "", "rest": ""}
            eid = str(body.get("event_id") or "")[:200]
            until = _parse_date(str(body.get("until") or "")) if body.get("weekly") else None
            if not eid:
                found = lesson_ops.clashes(conn, c.owner, lesson_ops.weekly(start, until), minutes)
                return {"one": lesson_ops.clash_text(found), "rest": ""}
            try:
                times = lesson_ops.moved_times(conn, c.owner["id"], eid, start, following=True)
            except lesson_ops.LessonError as e:
                return JSONResponse({"error": str(e)}, status_code=409)
            rest = lesson_ops.clashes(conn, c.owner, [s for _, s in times[1:]], minutes, {i for i, _ in times})
            return {"one": lesson_ops.clash_text(lesson_ops.clashes(conn, c.owner, [start], minutes, {eid})),
                    "rest": lesson_ops.clash_text(rest)}
        finally:
            conn.close()

    @app.post("/lessons/delete")
    async def lessons_delete(request: Request):
        form = await request.form()
        conn = db()
        try:
            c = ctx(request, conn)
            editable(c)
            try:
                with tx(conn):
                    n = lesson_ops.delete_lesson(conn, c.owner["id"], str(form.get("event_id", ""))[:200],
                                              following=bool(form.get("following")))
                msg = "Урок видалено" if n == 1 else f"Видалено {n} {_plural(n, 'урок', 'уроки', 'уроків')}"
            except lesson_ops.LessonError as e:
                msg = str(e)
        finally:
            conn.close()
        return _flash(request, _back(form), msg)

    @app.post("/lessons/move")
    async def lessons_move(request: Request):
        form = await request.form()
        conn = db()
        try:
            c = ctx(request, conn)
            if not c.is_admin:
                raise Forbidden()
            to = _int(form.get("to_user"))
            try:
                with tx(conn):
                    lesson_ops.move_lesson(conn, c.owner["id"], str(form.get("event_id", ""))[:200], to, c.viewer["email"])
                who = conn.execute("SELECT name, email FROM users WHERE id=?", (to,)).fetchone()
                msg = f"Урок передано: {who['name'] or who['email']}. Оплата за нього — цьому вчителю."
            except lesson_ops.LessonError as e:
                msg = str(e)
        finally:
            conn.close()
        return _flash(request, _back(form), msg)

    @app.post("/lessons/return")
    async def lessons_return(request: Request):
        form = await request.form()
        conn = db()
        try:
            c = ctx(request, conn)
            if not c.is_admin:
                raise Forbidden()
            try:
                with tx(conn):
                    lesson_ops.return_lesson(conn, c.owner["id"], str(form.get("event_id", ""))[:200], c.viewer["email"])
                msg = "Урок повернуто вчителю, від якого його передали"
            except lesson_ops.LessonError as e:
                msg = str(e)
        finally:
            conn.close()
        return _flash(request, _back(form), msg)

    @app.post("/students/new")
    async def students_new(request: Request):
        form = await request.form()
        conn = db()
        try:
            c = ctx(request, conn)
            editable(c)
            name = " ".join(str(form.get("name", "")).split())[:80]
            grade = " ".join(str(form.get("grade", "")).split())[:20]
            try:
                if not name:
                    raise lesson_ops.LessonError("Вкажіть ім'я")
                lesson_ops.check_names([name])
            except lesson_ops.LessonError as e:
                return _flash(request, "/students?new=1", str(e))
            with tx(conn):
                had = {r["id"] for r in conn.execute("SELECT id FROM children WHERE user_id=?", (c.owner["id"],))}
                cid = find_or_create_child(conn, c.owner["id"], name)
                if grade:
                    conn.execute("UPDATE children SET grade=? WHERE id=? AND grade=''", (grade, cid))
                lesson_ops.ensure_title(conn, c.owner["id"], name)
        finally:
            conn.close()
        msg = ("Учня додано. Уроки — у розкладі, кнопка «+ Урок»." if cid not in had
               else "Такий учень у журналі вже є — відкрито його сторінку.")
        return _flash(request, f"/students/child/{cid}", msg)

    @app.post("/students/child/{child_id}/transfer")
    async def child_transfer(request: Request, child_id: int):
        form = await request.form()
        conn = db()
        try:
            c = ctx(request, conn)
            if not c.is_admin:
                raise Forbidden()
            since = _parse_date(str(form.get("since", ""))) or jobs.kyiv_now().date()
            to = _int(form.get("to_user"))
            try:
                with tx(conn):
                    r = lesson_ops.transfer_child(conn, c.owner["id"], child_id, to, since, c.viewer["email"])
                who = conn.execute("SELECT name, email FROM users WHERE id=?", (to,)).fetchone()
                msg = (f"Учня передано: {who['name'] or who['email']} з {since:%d.%m}. Передано уроків: {r['moved']}; "
                       "нові уроки з календаря цього вчителя переходитимуть самі.")
                if r["groups"]:
                    msg += (f" Групових уроків з цією дитиною: {r['groups']} — вони лишилися тут; передайте їх "
                            "окремо (у вікні уроку) або змініть групу в календарі.")
            except lesson_ops.LessonError as e:
                msg = str(e)
        finally:
            conn.close()
        return _flash(request, f"/students/child/{child_id}", msg)

    @app.post("/students/child/{child_id}/transfer/cancel")
    async def child_transfer_cancel(request: Request, child_id: int):
        conn = db()
        try:
            c = ctx(request, conn)
            if not c.is_admin:
                raise Forbidden()
            with tx(conn):
                lesson_ops.cancel_transfer(conn, c.owner["id"], child_id)
        finally:
            conn.close()
        return _flash(request, f"/students/child/{child_id}",
                      "Передачу зупинено: нові уроки з календаря лишатимуться тут. Уже передані уроки — у новому вчителя.")

    @app.post("/api/mark")
    async def api_mark(request: Request):
        conn = db()
        try:
            c = ctx(request, conn)
            body = await _json_body(request)
            event_id = str(body.get("event_id", ""))
            exists = conn.execute("SELECT removed FROM events WHERE user_id=? AND event_id=?",
                                  (c.owner["id"], event_id)).fetchone()
            if not exists:
                return JSONResponse({"error": "Урок не знайдено"}, status_code=404)
            # a page or an offline queue from before the change: a mark on a hidden lesson would count nowhere
            if exists["removed"] == 2:
                return JSONResponse({"error": "Цей урок передано іншому вчителю — оновіть сторінку"}, status_code=409)
            if exists["removed"]:
                return JSONResponse({"error": "Урок прибрано з календаря або видалено — оновіть сторінку"},
                                    status_code=409)
            status = body.get("status") or None
            editable(c)   # an admin in a teacher's journal can do the same; changed_by shows who made the change
            try:
                with tx(conn):
                    save_mark(conn, c.owner["id"], event_id, status=status,
                              cancelled_by=body.get("cancelled_by"), late=bool(body.get("late")),
                              trial=bool(body.get("trial")), topic=str(body.get("topic", ""))[:500],
                              note=str(body.get("note", ""))[:2000],
                              homework=str(body.get("homework", ""))[:2000],
                              next_plan=str(body.get("next_plan", ""))[:2000],
                              format=body.get("format") or None,
                              absent_child_ids=[int(x) for x in body.get("absent", [])]
                              if "absent" in body else None,
                              late_child_ids=[int(x) for x in body.get("absent_late", [])],
                              child_reports=_reports(body.get("reports")),
                              subject_id=_subject(body["subject"]) if "subject" in body else KEEP,
                              changed_by=c.viewer["email"])
            except (ValueError, TypeError) as e:
                return JSONResponse({"error": str(e)}, status_code=400)
            return {"ok": True}
        finally:
            conn.close()

    # --- students ------------------------------------------------------------------
    @app.get("/students", response_class=HTMLResponse)
    def students(request: Request, f: str = ""):
        """The teacher's children as a list: search, next lesson, «Зв'язатися»; everyone in a group on their own row."""
        conn = db()
        try:
            c = ctx(request, conn)
            uid = c.owner["id"]
            kids = conn.execute(
                """SELECT c.* FROM children c WHERE c.user_id=? AND (c.archived<>'' OR EXISTS (
                     SELECT 1 FROM title_members tm JOIN titles t ON t.id=tm.title_id WHERE tm.child_id=c.id AND t.hidden=0))""",
                (uid,)).fetchall()
            color = _kid_colors(conn, uid)
            now = jobs.kyiv_now()
            today = now.date()
            m_start, m_end = month_bounds(today.year, today.month)
            lessons = load_lessons(conn, c.owner, m_start - timedelta(days=730), max(m_end, today + timedelta(days=62)))
            confirmed = stats.confirmed_child_ids(conn, uid, [l for l in lessons if l.day < m_end])
            _, unknown = stats.month_children([l for l in lessons if m_start <= l.day < m_end], confirmed)
            nxt, last = {}, {}
            for l in sorted(lessons, key=lambda l: l.start):
                if l.status == "cancelled":
                    continue
                for m in l.members:
                    if l.start >= now:
                        nxt.setdefault(m.child_id, l.start)
                    elif l.status == "done" and not m.absent:
                        last[m.child_id] = l.start
            conducted, ahead = _lesson_counts(lessons, now)
            rows, archive = [], []
            for k in sorted(kids, key=lambda k: _uk_key(k["name"])):
                row = {"id": k["id"], "name": k["name"], "full_name": k["full_name"], "status": k["status"],
                       "grade": k["grade"], "color": color.get(k["id"], _readable(PALETTE[0])),
                       "key": f"{k['name']} {k['full_name']}".strip().lower(),
                       "conducted": conducted.get(k["id"], 0), "upcoming": ahead.get(k["id"], 0),
                       "next": _when(nxt[k["id"]], today) if k["id"] in nxt else "",
                       "last": last[k["id"]].strftime("%d.%m") if k["id"] in last else ""}
                if k["archived"]:
                    row |= {"kind": k["archived_kind"], "when": _dmy(k["archived"])[:5]}
                    archive.append(row)
                else:
                    rows.append(row)
            counts = {"all": len(rows), "trial": sum(r["status"] == "trial" for r in rows),
                      "nofio": sum(not r["full_name"] for r in rows), "archive": len(archive)}
            shown = archive if f == "archive" else rows
            shown = [r for r in shown if f != "trial" or r["status"] == "trial"]
            shown = [r for r in shown if f != "nofio" or not r["full_name"]]
            return render(request, "students.html", c, rows=shown, counts=counts, f=f if f in counts else "all",
                          book=_contact_book(conn, uid, [r["id"] for r in rows]), month_unknown=len(unknown),
                          kids=_kid_choices(rows))
        finally:
            conn.close()

    @app.get("/students/titles", response_class=HTMLResponse)
    def students_titles(request: Request, hidden: int = 0):
        """Calendar names (colors, groups, prices, merging, hiding) and ПІБ/class for the sheet — the old students page."""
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
            # «Додати дитину»: the school's students, plus this teacher's real students not identified yet
            picker = [{"v": f"s:{e.id}", "name": e.label, "full": e.name if e.full_name else "",
                       "grade": e.grade, "who": ", ".join(e.teachers)} for e in school.registry(conn)]
            picker += [{"v": str(ch["id"]), "name": ch["name"], "full": "", "grade": ch["grade"], "who": "без ПІБ"}
                       for ch in children if not ch["student_id"] and ch["id"] in confirmed]
            return render(request, "students_titles.html", c, titles=titles, aliases=aliases, members=members,
                          subjects=teacher_subjects(conn, uid), picker=picker,
                          children=children, show_hidden=bool(hidden), month_real=len(real),
                          month_unknown=len(unknown), month_label=f"{MONTHS[today.month - 1].lower()}")
        finally:
            conn.close()

    @app.post("/api/title/{title_id}")
    async def api_title(request: Request, title_id: int):
        conn = db()
        try:
            c = ctx(request, conn)
            body = await _json_body(request)
            if "price" in body and not c.is_admin:
                raise Forbidden("Оплату за учня задає адміністратор")
            editable(c)
            uid = c.owner["id"]
            t = conn.execute("SELECT * FROM titles WHERE id=? AND user_id=?", (title_id, uid)).fetchone()
            if not t:
                return JSONResponse({"error": "Не знайдено"}, status_code=404)
            with tx(conn):
                if "merge_into" in body and body["merge_into"]:
                    target = conn.execute("SELECT id FROM titles WHERE id=? AND user_id=?",
                                          (_int(body["merge_into"]), uid)).fetchone()
                    if not target:
                        return JSONResponse({"error": "Не знайдено"}, status_code=404)
                    merge_titles(conn, uid, title_id, target["id"])
                if body.get("unmerge"):
                    conn.execute("UPDATE titles SET alias_of=NULL WHERE id=? AND user_id=?", (title_id, uid))
                if "subject" in body:
                    sid = _subject(body["subject"])
                    if sid is not None and not subject_exists(conn, sid):
                        return JSONResponse({"error": "Такого предмета немає"}, status_code=400)
                    conn.execute("UPDATE titles SET subject_id=? WHERE id=?", (sid, title_id))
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
                    if value.startswith("s:") and value[2:].isdigit():
                        # a school student: this teacher's child for them (created if the teacher had none)
                        if not school.resolve(conn, int(value[2:])):
                            return JSONResponse({"error": "Не знайдено"}, status_code=404)
                        child_id = school.child_for(conn, uid, int(value[2:]))
                    elif value.isdigit():
                        child_id = int(value)
                    else:
                        # a new child, added on purpose — any teacher can create a school student
                        child_id = find_or_create_child(conn, uid, value)
                        school.link(conn, child_id, create=True, created_by=c.viewer["id"])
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
        conn = db()
        try:
            c = ctx(request, conn)
            body = await _json_body(request)
            editable(c)
            uid = c.owner["id"]
            ch = conn.execute("SELECT * FROM children WHERE id=? AND user_id=?", (child_id, uid)).fetchone()
            if not ch:
                return JSONResponse({"error": "Не знайдено"}, status_code=404)
            if body.get("archive") in ("deleted", "hidden") or body.get("restore"):
                return _archive_child(request, conn, c, ch, body)
            with tx(conn):
                if body.get("merge_into"):
                    target = _int(body["merge_into"])
                    if not conn.execute("SELECT 1 FROM children WHERE id=? AND user_id=?", (target, uid)).fetchone():
                        return JSONResponse({"error": "Не знайдено"}, status_code=404)
                    merge_children(conn, uid, child_id, target)
                    into = conn.execute("SELECT name FROM children WHERE id=?", (target,)).fetchone()["name"]
                    request.session["flash"] = f"«{ch['name']}» і «{into}» тепер одна дитина: «{into}»."
                    return {"ok": True}
                if "status" in body:
                    if body["status"] not in ("regular", "trial", "declined"):
                        return JSONResponse({"error": "status"}, status_code=400)
                    conn.execute("UPDATE children SET status=? WHERE id=?", (body["status"], child_id))
                fields = {}
                if "goals" in body:
                    fields["goals"] = str(body["goals"]).strip()[:2000]
                for f in ("full_name", "grade", "name", "school", "level"):
                    if f in body:
                        val = " ".join(str(body[f]).split())[:200]
                        if f == "name" and not val:
                            continue
                        fields[f] = val
                if "contacts" in body:
                    fields["contacts"] = contacts.dumps(contacts.clean(body["contacts"]))
                # full name, grade, school and contacts are the school student's — every teacher sees the change
                school.update_child(conn, child_id, fields)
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
    def match_page(request: Request, refresh: int = 0):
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
            return render(request, "match.html", c, rows=rows, roster=roster, error=error,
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
            confirmed: set[int] = set()
            if action == "hide_selected" or action.startswith("hide:"):
                today = jobs.kyiv_now().date()
                history = load_lessons(conn, c.owner, today - timedelta(days=730), today + timedelta(days=62))
                confirmed = stats.confirmed_child_ids(conn, uid, history)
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
                        school.update_child(conn, ch["id"], {"full_name": pib, "grade": grade}, pib_auto=0)
                        changed += 1
                msg = f"Збережено ({changed})"
                if action == "auto":
                    done = matching.apply_confident(conn, uid, matching.load_roster(conn, uid))
                    msg = f"Підібрано автоматично: {len(done)}. Перевірте позначені «авто»."
                elif action == "hide_selected" or action.startswith("hide:"):
                    ids = ([int(x) for x in form.getlist("hide_ids") if str(x).isdigit()] if action == "hide_selected"
                           else [int(action[5:])] if action[5:].isdigit() else [])
                    hidden, kept = [], []
                    for cid in ids:
                        h, k = _hide_non_lesson(conn, uid, cid, confirmed)
                        hidden += h
                        kept += k
                    if hidden:
                        msg = (f"Сховано: {', '.join('«' + t + '»' for t in dict.fromkeys(hidden))}. Це більше не рахується "
                               "в ЗП і не пишеться в таблицю. Повернути можна в «Учні» → «Показати приховані».")
                    else:
                        msg = "Нічого не сховано."
                    if kept:
                        msg += (f" Не сховано {', '.join('«' + t + '»' for t in dict.fromkeys(kept))}: там є справжні учні — "
                                "приберіть зайве ім'я з групи в «Учні».")
        finally:
            conn.close()
        return _flash(request, "/students/match", msg)

    def _archive_child(request: Request, conn: sqlite3.Connection, c, ch, body: dict):
        """«Учні» swipe / «⋯» actions. Nothing is erased: «Видалити» takes the child off the list (lessons stay in pay
        and the sheet), «Приховати: не учень» also hides its calendar names (refused once a lesson was conducted —
        that would change the pay). «Повернути» undoes either."""
        uid, child_id, name = c.owner["id"], ch["id"], ch["name"]
        today = jobs.kyiv_now().date()
        if body.get("restore"):
            with tx(conn):
                if ch["archived_kind"] == "hidden":
                    ids = [r[0] for r in conn.execute("SELECT title_id FROM title_members WHERE child_id=?", (child_id,))]
                    marks = ",".join("?" * len(ids))
                    if ids:
                        conn.execute(f"UPDATE titles SET hidden=0 WHERE user_id=? AND (id IN ({marks}) OR alias_of IN ({marks}))",
                                     (uid, *ids, *ids))
                conn.execute("UPDATE children SET archived='', archived_kind='' WHERE id=?", (child_id,))
            request.session["flash"] = f"«{name}» знову в списку учнів."
            return {"ok": True}
        kind = body["archive"]
        msg = f"«{name}» в архіві. Повернути можна у фільтрі «Архів»."
        if kind == "hidden":
            history = load_lessons(conn, c.owner, today - timedelta(days=730), today + timedelta(days=62))
            conducted, _ = _lesson_counts(history, jobs.kyiv_now())
            if conducted.get(child_id):
                n = conducted[child_id]
                return JSONResponse({"error": f"У «{name}» {n} {_plural(n, 'проведений урок', 'проведені уроки', 'проведених уроків')}"
                                     " — вони в ЗП і таблиці, тому приховати як «не учня» не можна."}, status_code=409)
            confirmed = stats.confirmed_child_ids(conn, uid, history)
        with tx(conn):
            if kind == "hidden":
                _, kept = _hide_non_lesson(conn, uid, child_id, confirmed)
                if kept:
                    msg += (f" Не сховано {', '.join('«' + t + '»' for t in dict.fromkeys(kept))}: там є справжні учні — "
                            "приберіть зайве ім'я з групи в «Назви з календаря й ПІБ».")
            conn.execute("UPDATE children SET archived=?, archived_kind=? WHERE id=?", (today.isoformat(), kind, child_id))
        request.session["flash"] = msg
        return {"ok": True}

    def _hide_non_lesson(conn: sqlite3.Connection, uid: int, child_id: int, confirmed: set[int]) -> tuple[list, list]:
        """Hides calendar titles containing this "child" if no real student is next to it.
        «Пані Марія, день народження» parses as two people — the whole title is hidden; a real group is left alone."""
        hidden, kept = [], []
        rows = conn.execute(
            """SELECT t.id, t.title FROM titles t JOIN title_members tm ON tm.title_id=t.id
               WHERE t.user_id=? AND tm.child_id=? AND t.hidden=0""", (uid, child_id)).fetchall()
        for t in rows:
            others = [r[0] for r in conn.execute(
                "SELECT child_id FROM title_members WHERE title_id=? AND child_id<>?", (t["id"], child_id))]
            if any(o in confirmed for o in others):
                kept.append(t["title"])
                continue
            conn.execute("UPDATE titles SET hidden=1 WHERE id=? AND user_id=?", (t["id"], uid))
            conn.execute("UPDATE titles SET hidden=1 WHERE alias_of=? AND user_id=?", (t["id"], uid))
            hidden.append(t["title"])
        return hidden, kept

    @app.get("/students/child/{child_id}", response_class=HTMLResponse)
    def child_history(request: Request, child_id: int, p: str = ""):
        conn = db()
        try:
            c = ctx(request, conn)
            ch = conn.execute("SELECT * FROM children WHERE id=? AND user_id=?", (child_id, c.owner["id"])).fetchone()
            if not ch:
                return HTMLResponse("Не знайдено", status_code=404)
            now = jobs.kyiv_now()
            today = now.date()
            lessons = load_lessons(conn, c.owner, today - timedelta(days=730), today + timedelta(days=62),
                                   include_hidden=True)
            mine = [(l, m) for l in lessons for m in l.members if m.child_id == child_id]
            # the next few lessons apart, so months of planned lessons do not push the history down
            upcoming = [(l, m) for l, m in mine if l.start > now and l.status != "cancelled"][:3]
            past = [(l, m) for l, m in reversed(mine) if l.start <= now]
            months = sorted({(l.day.year, l.day.month) for l, _ in past}, reverse=True)
            sel = None
            if re.fullmatch(r"\d{4}-\d{2}", p):
                sel = (int(p[:4]), int(p[5:]))
                past = [(l, m) for l, m in past if (l.day.year, l.day.month) == sel]
            summary = stats.child_summary(past)
            sid = school.resolve(conn, ch["student_id"]) if ch["student_id"] else None
            cts = contacts.load(ch["contacts"])
            conducted, ahead = _lesson_counts([l for l, _ in mine], now)
            colors = _kid_colors(conn, c.owner["id"])
            listed = [{"id": k["id"], "name": k["name"], "full_name": k["full_name"], "grade": k["grade"],
                       "color": colors.get(k["id"], _readable(PALETTE[0]))}
                      for k in sorted(_listed_children(conn, c.owner["id"]), key=lambda k: _uk_key(k["name"]))
                      if k["id"] != child_id]
            return render(request, "child.html", c, child=ch, upcoming=upcoming, past=past, student_id=sid,
                          kids=_kid_choices(listed), conducted=conducted.get(child_id, 0), ahead=ahead.get(child_id, 0),
                          archived_when=_dmy(ch["archived"])[:5] if ch["archived"] else "",
                          transfer=lesson_ops.transfer_of(conn, c.owner["id"], child_id),
                          now_date=today.isoformat(),
                          move_to=_other_teachers(conn, c.owner["id"]) if c.is_admin else [],
                          contacts_list=contacts.ordered(cts), people=contacts.people(cts), WHO=contacts.WHO,
                          others=school.other_teachers(conn, sid, c.owner["id"]),
                          months=[(f"{y}-{mo:02d}", f"{MONTHS[mo - 1]} {y}") for y, mo in months],
                          period=f"{sel[0]}-{sel[1]:02d}" if sel else "", summary=summary)
        finally:
            conn.close()

    # --- month ---------------------------------------------------------------------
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
            if not (1 <= m <= 12 and 2000 < y < 3000):
                raise BadRequest("Такого місяця немає")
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
            w.writerow([_csv_text(r[0]), r[1], r[2], fmt_hours(r[3])])
        return Response("﻿" + buf.getvalue(), media_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": f'attachment; filename="{name}.csv"'})

    # --- sheet ---------------------------------------------------------------------
    @app.get("/sheet", response_class=HTMLResponse)
    def sheet_page(request: Request):
        conn = db()
        try:
            c = ctx(request, conn)
            logs = conn.execute("SELECT * FROM sync_log WHERE user_id=? AND kind='sheet' ORDER BY id DESC LIMIT ?",
                                (c.owner["id"], LOG_LIMIT)).fetchall()
            total = conn.execute("SELECT COUNT(*) FROM sync_log WHERE user_id=? AND kind='sheet'",
                                 (c.owner["id"],)).fetchone()[0]
            today = jobs.kyiv_now().date()
            months = [add_months(today.year, today.month, d) for d in (-1, 0, 1)]
            return render(request, "sheet.html", c, logs=[_report(r) for r in logs], logs_total=total,
                          logs_shown=LOG_SHOWN, months=months)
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
                if y.isdigit() and m.isdigit() and 1 <= int(m) <= 12 and 2000 < int(y) < 3000:
                    months.append((int(y), int(m)))
            planned = form.get("planned") == "1"
            with tx(conn):   # remembered: the automatic updates (15th, last day) do the same
                conn.execute("UPDATE users SET sheet_planned=? WHERE id=?", (int(planned), c.owner["id"]))
            jobs.update_sheet(conn, settings, c.owner["id"], trigger="manual", months=months or None,
                              force=form.get("force") == "1", planned=planned)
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
    def setup_page(request: Request):
        conn = db()
        try:
            c = ctx(request, conn)
            c = Ctx(c.viewer, c.viewer, c.teachers)   # only our own settings
            school, other, suggested, err = _list_calendars(c.viewer)
            selected = {x["id"] for x in cals_mod.user_calendars(c.viewer)}
            return render(request, "setup.html", c, school=school, other=other, suggested=suggested,
                          selected=selected, error=_pop_flash(request) or err)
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
                return _flash(request, "/setup", "Виберіть хоча б один календар з уроками")
            with tx(conn):
                cals_mod.save_user_calendars(conn, c.viewer["id"], chosen)
                sid = jobs.parse_sheet_id(str(form.get("sheet_url", "")))
                if sid:
                    conn.execute("UPDATE users SET sheet_id=? WHERE id=?", (sid, c.viewer["id"]))
            request.session["as_uid"] = c.viewer["id"]
        finally:
            conn.close()
        return RedirectResponse("/", status_code=303)

    # --- settings ------------------------------------------------------------------
    @app.get("/settings", response_class=HTMLResponse)
    def settings_page(request: Request, warn: str = ""):
        conn = db()
        try:
            c = ctx(request, conn)
            school, other, suggested, cal_error = ([], [], set(), "") if c.readonly else _list_calendars(c.owner)
            chosen = cals_mod.user_calendars(c.owner)
            device_count = conn.execute("SELECT COUNT(*) FROM sessions WHERE user_id=?", (c.viewer["id"],)).fetchone()[0]
            return render(request, "settings.html", c, school=school, other=other, suggested=suggested,
                          chosen=chosen, selected={x["id"] for x in chosen}, cal_error=cal_error, warn=warn,
                          device_count=max(device_count, 1))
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
        return _flash(request, "/settings", msg)

    # --- administration ------------------------------------------------------------
    def require_admin(request: Request, conn: sqlite3.Connection) -> Ctx:
        c = ctx(request, conn)
        if not c.is_admin:
            raise Forbidden()
        return c

    def _ym(y: int, m: int) -> tuple[int, int]:
        today = jobs.kyiv_now().date()
        return (y, m) if 1 <= m <= 12 and y > 2000 else (today.year, today.month)

    @app.get("/admin", response_class=HTMLResponse)
    def admin(request: Request, y: int = 0, m: int = 0, sort: str = "name"):
        conn = db()
        try:
            c = require_admin(request, conn)
            y, m = _ym(y, m)
            st = stats.school_stats(conn, y, m, jobs.kyiv_now())
            sort = sort if sort in stats.TEACHER_SORTS else "name"
            st.teachers.sort(key=stats.TEACHER_SORTS[sort][1])
            last_sync = {
                r["user_id"]: _report(r) for r in conn.execute(
                    "SELECT * FROM sync_log WHERE id IN (SELECT MAX(id) FROM sync_log WHERE kind='sheet' GROUP BY user_id)")
            }
            return render(request, "admin.html", c, st=st, y=y, m=m, last_sync=last_sync,
                          hv=stats.heat_view(st.heat, y, m), at=stats.attention(conn, jobs.kyiv_now()),
                          debts=payments.debts(conn, jobs.kyiv_now().date()),
                          sort=sort, SORTS={k: v[0] for k, v in stats.TEACHER_SORTS.items()},
                          prev=add_months(y, m, -1), nxt=add_months(y, m, 1), HEAT_HOURS=stats.HEAT_HOURS,
                          STATUS_LABELS=stats.STATUS_LABELS)
        finally:
            conn.close()

    @app.get("/admin/load", response_class=HTMLResponse)
    def admin_load(request: Request, uid: int = 0, y: int = 0, m: int = 0):
        """One teacher's load: the month "like the sheet" and the busy map."""
        conn = db()
        try:
            c = require_admin(request, conn)
            y, m = _ym(y, m)
            teachers = conn.execute(
                "SELECT * FROM users WHERE role='tutor' OR calendar_id IS NOT NULL ORDER BY name COLLATE NOCASE, email"
            ).fetchall()
            t = next((x for x in teachers if x["id"] == uid), teachers[0] if teachers else None)
            grid = hv = None
            if t is not None:
                start, end = month_bounds(y, m)
                lessons = load_lessons(conn, t, start, end)
                grid = stats.teacher_grid(lessons, y, m, jobs.kyiv_now().date())
                hv = stats.heat_view(stats.heat_counts(lessons), y, m)
            book = _contact_book(conn, t["id"], (r["child_id"] for r in grid["rows"])) if grid else {}
            return render(request, "admin_load.html", c, teachers=teachers, t=t, grid=grid, hv=hv, y=y, m=m, book=book,
                          prev=add_months(y, m, -1), nxt=add_months(y, m, 1))
        finally:
            conn.close()

    @app.get("/admin/payments", response_class=HTMLResponse)
    def admin_payments(request: Request, y: int = 0, m: int = 0, f: str = "all"):
        """What the parents owe and have paid (payments.py). Teachers never see these sums."""
        conn = db()
        try:
            c = require_admin(request, conn)
            y, m = _ym(y, m)
            today = jobs.kyiv_now().date()
            ov = payments.overview(conn, y, m, today)
            lists = {"all": ov.payers, "debt": ov.debtors, "paid": [p for p in ov.payers if p.status == "paid"]}
            f = f if f in lists else "all"
            book = {}
            by_teacher: dict[int, list[int]] = {}
            for p in lists[f]:
                for cid, uid in p.children.items():
                    by_teacher.setdefault(uid, []).append(cid)
            for uid, ids in by_teacher.items():
                book |= _contact_book(conn, uid, ids)
            # one child per payer: the contacts of a school student are the same at every teacher
            reach = {p.key: next((cid for cid in sorted(p.children) if cid in book), None) for p in lists[f]}
            book = {cid: book[cid] for cid in reach.values() if cid}
            return render(request, "admin_payments.html", c, ov=ov, rows=sorted(
                              lists[f], key=lambda p: _uk_key(p.full_name or p.name)),
                          f=f, counts={k: len(v) for k, v in lists.items()}, y=y, m=m, book=book, reach=reach,
                          prev=add_months(y, m, -1), nxt=add_months(y, m, 1), today_iso=today.isoformat(),
                          reminder=lambda p: payments.reminder(p, y, m), STATUS_LABELS=payments.STATUS_LABELS,
                          METHODS=payments.METHODS, since=ov.since,
                          since_choices=payments.month_choices(today, ov.since),
                          back=f"/admin/payments?y={y}&m={m}" + (f"&f={f}" if f != "all" else ""))
        finally:
            conn.close()

    @app.get("/admin/payroll.csv")
    def admin_payroll_csv(request: Request, y: int = 0, m: int = 0):
        """Monthly payroll sheet for the accountant (Excel opens it as a table). No payout details — sums only."""
        conn = db()
        try:
            require_admin(request, conn)
            y, m = _ym(y, m)
            st = stats.school_stats(conn, y, m, jobs.kyiv_now())
        finally:
            conn.close()
        num = lambda v: f"{round(v, 2):g}".replace(".", ",")
        buf = io.StringIO()
        w = csv.writer(buf, delimiter=";")
        w.writerow([f"Відомість ЗП — {MONTHS[m - 1].lower()} {y}"])
        w.writerow(["Вчитель", "Пошта", "Уроків", "Проведено", "Годин", "Нараховано, грн", "Ще не позначено, грн",
                    "Виплачено, грн", "Залишок, грн", "Статус"])
        tot = [0.0] * 5
        for ts in st.teachers:
            p = ts.payroll
            w.writerow([_csv_text(ts.user["name"] or ts.user["email"]), _csv_text(ts.user["email"]), ts.lessons,
                        ts.done, num(ts.hours),
                        num(p.accrued), num(p.planned), num(p.paid), num(p.remaining), stats.STATUS_LABELS[p.status]])
            for i, v in enumerate((ts.hours, p.accrued, p.planned, p.paid, p.remaining)):
                tot[i] += v
        w.writerow(["Разом", "", st.lessons, st.done, *[num(v) for v in tot], ""])
        name = f"vidomist-zp-{y}-{m:02d}.csv"
        return Response("\ufeff" + buf.getvalue(), media_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": f'attachment; filename="{name}"'})

    @app.get("/admin/log", response_class=HTMLResponse)
    def admin_log(request: Request, uid: int = 0):
        """Change log of marks: who changed what and when (last 300)."""
        conn = db()
        try:
            c = require_admin(request, conn)
            people = {r["email"]: r for r in conn.execute("SELECT * FROM users")}
            teachers = conn.execute(
                "SELECT * FROM users WHERE calendar_id IS NOT NULL ORDER BY name COLLATE NOCASE, email").fetchall()
            rows = conn.execute(
                """SELECT l.*, e.title, e.start_utc, u.name AS owner_name, u.email AS owner_email
                   FROM mark_log l JOIN users u ON u.id = l.user_id
                   LEFT JOIN events e ON e.user_id = l.user_id AND e.event_id = l.event_id
                   WHERE (? = 0 OR l.user_id = ?) ORDER BY l.id DESC LIMIT 300""", (uid, uid)).fetchall()
            items = []
            for r in rows:
                who = people.get(r["changed_by"] or "")
                start = (_parse_utc(r["start_utc"]).astimezone(KYIV)
                         if r["start_utc"] else None)
                items.append({
                    "when": datetime.fromisoformat(r["changed_at"]).replace(tzinfo=timezone.utc).astimezone(KYIV),
                    "who": (who["name"] or who["email"]) if who else (r["changed_by"] or "—"),
                    "by_admin": bool(r["changed_by"]) and r["changed_by"] != r["owner_email"],
                    "owner": r["owner_name"] or r["owner_email"], "title": r["title"] or "урок", "start": start,
                    "status": r["status"], "cancelled_by": r["cancelled_by"], "late": r["late"], "what": r["what"],
                })
            current = next((x for x in teachers if x["id"] == uid), None)
            return render(request, "admin_log.html", c, batches=stats.log_batches(items), teachers=teachers, uid=uid,
                          current=current)
        finally:
            conn.close()

    @app.get("/admin/teacher/{uid}", response_class=HTMLResponse)
    def admin_teacher(request: Request, uid: int, y: int = 0, m: int = 0):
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
                          all_subjects=conn.execute("SELECT * FROM subjects ORDER BY name COLLATE NOCASE").fetchall(),
                          mine=teacher_subjects(conn, uid),
                          DETAIL_FIELDS=stats.DETAIL_FIELDS, SECRET_DETAILS=stats.SECRET_DETAILS,
                          STATUS_LABELS=stats.STATUS_LABELS,
                          titles=titles, today_iso=jobs.kyiv_now().date().isoformat(),
                          rate_history=_rate_history(conn, uid))
        finally:
            conn.close()

    def _rate_history(conn: sqlite3.Connection, uid: int) -> list[tuple[str, rates.Rates]]:
        """Newest first: («з грудня 2026», rates), …, («раніше», rates)."""
        out = []
        for month, r in reversed(rates.timeline(conn, uid)):
            label = f"з {MONTHS_GEN[int(month[5:]) - 1]} {month[:4]}" if month else "раніше"
            out.append((label, r))
        return out

    @app.get("/admin/subjects", response_class=HTMLResponse)
    def admin_subjects(request: Request):
        conn = db()
        try:
            c = require_admin(request, conn)
            subjects = conn.execute(
                """SELECT s.id, s.name, COUNT(u.id) AS teachers,
                          GROUP_CONCAT(COALESCE(NULLIF(u.name, ''), u.email), ', ') AS names
                   FROM subjects s LEFT JOIN teacher_subjects ts ON ts.subject_id=s.id
                   LEFT JOIN users u ON u.id=ts.user_id
                   GROUP BY s.id ORDER BY s.name COLLATE NOCASE""").fetchall()
            without = conn.execute(
                """SELECT id, name, email FROM users u
                   WHERE (role='tutor' OR calendar_id IS NOT NULL)
                     AND NOT EXISTS (SELECT 1 FROM teacher_subjects ts WHERE ts.user_id=u.id)
                   ORDER BY name COLLATE NOCASE, email""").fetchall()
            return render(request, "admin_subjects.html", c, subjects=subjects, without=without)
        finally:
            conn.close()

    @app.get("/admin/students", response_class=HTMLResponse)
    def admin_students(request: Request):
        conn = db()
        try:
            c = require_admin(request, conn)
            entries = school.registry(conn)
            return render(request, "admin_students.html", c, entries=entries,
                          dups=school.possible_duplicates(entries))
        finally:
            conn.close()

    @app.get("/admin/access", response_class=HTMLResponse)
    def admin_access(request: Request):
        conn = db()
        try:
            c = require_admin(request, conn)
            allow = conn.execute("SELECT * FROM allowlist ORDER BY email").fetchall()
            return render(request, "admin_access.html", c, allow=allow,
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
                    elif (target := conn.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()) is None:
                        msg = "Вчителя не знайдено"
                    else:
                        # a change applies from the 1st of this month; earlier months keep their rates (rates.py)
                        today = jobs.kyiv_now().date()
                        if rates.change(conn, target, rates.Rates(ri, rg, sh), today, c.viewer["email"]):
                            msg = (f"Нова ставка діє з 1 {MONTHS_GEN[today.month - 1]} {today.year} — "
                                   "попередні місяці лишаються за старою")
                elif action == "details":
                    data = {k: str(form.get(k, "")) for k, _ in stats.DETAIL_FIELDS}
                    row = conn.execute("SELECT payout_details FROM users WHERE id=?", (uid,)).fetchone()
                    if row:
                        saved = stats.read_details(settings.secret_key, row)
                        for k in stats.SECRET_DETAILS:   # the form shows them masked and empty: empty = unchanged
                            if not data[k].strip():
                                data[k] = saved.get(k, "")
                        conn.execute("UPDATE users SET payout_details=? WHERE id=?",
                                     (stats.write_details(settings.secret_key, data), uid))
                elif action == "details_clear":
                    conn.execute("UPDATE users SET payout_details=NULL WHERE id=?", (uid,))
                    msg = "Реквізити стерто"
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
                elif action == "parent_payment":
                    amount, paid_on = _num(form.get("amount")), _parse_date(str(form.get("paid_on", "")))
                    cid = _int(form.get("child_id"))
                    method = str(form.get("method", ""))
                    if not conn.execute("SELECT 1 FROM children WHERE id=?", (cid,)).fetchone():
                        msg = "Дитину не знайдено"
                    elif not amount or amount > payments.MAX_AMOUNT or not paid_on:
                        msg = "Вкажіть суму й дату оплати"
                    else:
                        payments.add_payment(conn, cid, amount, paid_on,
                                             method if method in payments.METHODS else "інше",
                                             str(form.get("note", "")), c.viewer["email"])
                        msg = f"Оплату записано: {fmt_money(amount)} грн"
                elif action == "parent_payment_delete":
                    conn.execute("DELETE FROM parent_payments WHERE id=?", (_int(form.get("payment_id")),))
                    msg = "Оплату видалено"
                elif action == "parents_since":
                    ys, _, ms = str(form.get("ym", "")).partition("-")
                    sy, sm = (int(ys), int(ms)) if ys.isdigit() and ms.isdigit() else (0, 0)
                    if not (2000 < sy < 2100 and 1 <= sm <= 12):
                        msg = "Виберіть місяць"
                    else:
                        payments.set_since(conn, sy, sm)
                        msg = f"Облік оплат ведеться з {MONTHS_GEN[sm - 1]} {sy}"
                elif action == "subject_add":
                    name = " ".join(str(form.get("name", "")).split())[:60]
                    if not name:
                        msg = "Вкажіть назву предмета"
                    elif _subject_taken(conn, name):
                        msg = "Такий предмет уже є"
                    else:
                        conn.execute("INSERT INTO subjects(name) VALUES (?)", (name,))
                        msg = "Предмет додано"
                elif action == "subject_rename":
                    name = " ".join(str(form.get("name", "")).split())[:60]
                    sid = int(form.get("subject_id", 0) or 0)
                    clash = _subject_taken(conn, name, sid)
                    if not name or clash:
                        msg = "Такий предмет уже є" if clash else "Вкажіть назву предмета"
                    else:
                        conn.execute("UPDATE subjects SET name=? WHERE id=?", (name, sid))
                        msg = "Перейменовано"
                elif action == "subject_delete":
                    sid = int(form.get("subject_id", 0) or 0)
                    # lessons that had it fall back to the title's / teacher's main subject
                    conn.execute("UPDATE titles SET subject_id=NULL WHERE subject_id=?", (sid,))
                    conn.execute("UPDATE marks SET subject_id=NULL WHERE subject_id=?", (sid,))
                    conn.execute("DELETE FROM teacher_subjects WHERE subject_id=?", (sid,))
                    conn.execute("DELETE FROM subjects WHERE id=?", (sid,))
                    msg = "Предмет видалено"
                elif action == "teacher_subjects":
                    known = {r["id"] for r in conn.execute("SELECT id FROM subjects")}
                    chosen = [int(x) for x in form.getlist("subjects") if str(x).isdigit() and int(x) in known]
                    main = int(form.get("main_subject", 0) or 0)
                    if main in chosen:      # the main subject goes first — lessons count as it by default
                        chosen.remove(main)
                        chosen.insert(0, main)
                    conn.execute("DELETE FROM teacher_subjects WHERE user_id=?", (uid,))
                    conn.executemany("INSERT INTO teacher_subjects(user_id, subject_id, position) VALUES (?,?,?)",
                                     [(uid, sid, pos) for pos, sid in enumerate(chosen)])
                    msg = "Предмети збережено"
                elif action == "student_merge":
                    keep = int(form.get("keep_id", 0) or 0)
                    drops = [int(x) for x in form.getlist("drop_id") if str(x).isdigit() and int(x) != keep]
                    drops = [d for d in drops if school.resolve(conn, d)]
                    if keep and school.resolve(conn, keep) and drops:
                        for d in drops:
                            school.merge(conn, keep, d)
                        msg = f"Об'єднано з учнем № {keep}: " + ", ".join(f"№ {d}" for d in drops)
                    else:
                        msg = "Виберіть двох різних учнів"
                elif action == "payout_delete":
                    conn.execute("DELETE FROM payouts WHERE id=? AND user_id=?", (int(form.get("payout_id", 0)), uid))
                    msg = "Виплату видалено"
        finally:
            conn.close()
        return _flash(request, back, msg)

    @app.post("/api/admin/title-price")
    async def admin_title_price(request: Request):
        conn = db()
        try:
            require_admin(request, conn)
            body = await _json_body(request)
            t = conn.execute("SELECT id FROM titles WHERE id=? AND user_id=?",
                             (_int(body.get("title_id", 0)), _int(body.get("user_id", 0)))).fetchone()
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
            # an explicit choice of one's "own" journal is remembered too, so the automatic teacher choice does not kick in
            request.session["as_uid"] = uid if uid else c.viewer["id"]
        finally:
            conn.close()
        nxt = str(form.get("next", "/"))
        if not nxt.startswith("/") or nxt.startswith("//") or "\\" in nxt:   # browsers read «/\evil.com» as «//evil.com»
            nxt = "/"
        return RedirectResponse(nxt, status_code=303)

    @app.get("/healthz")
    def healthz():
        return {"ok": True}

    @app.get("/sw.js")
    def service_worker():
        # from the site root, so the service worker controls every page
        return Response((HERE / "static" / "sw.js").read_text(encoding="utf-8"),
                        media_type="application/javascript",
                        headers={"Cache-Control": "no-cache", "Service-Worker-Allowed": "/"})

    @app.get("/privacy", response_class=HTMLResponse)
    def privacy(request: Request):
        # public page: Google requires it to publish the OAuth app
        return render(request, "privacy.html", None, contact_email=settings.contact_email)

    @app.get("/offline", response_class=HTMLResponse)
    def offline(request: Request):
        return render(request, "offline.html", None, notice="")   # cached by the service worker for long

    if settings.demo:
        from . import demo

        @app.get("/demo/login")
        def demo_login(request: Request, who: str = "tutor"):
            email = demo.ADMIN_EMAIL if who == "admin" else demo.TUTOR_EMAIL
            conn = db()
            try:
                user = conn.execute("SELECT id FROM users WHERE email=?", (email,)).fetchone()
                token = sessions.start(conn, user["id"], user_agent(request), replaces=request.session.get("sid"))
            finally:
                conn.close()
            request.session.clear()
            request.session["uid"] = user["id"]
            request.session["sid"] = token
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


# --- small helpers ---------------------------------------------------------------

def _initials(name: str) -> str:
    """«Олена Коваль» → «ОК», «Вчитель (демо)» → «В»: letters for the avatar."""
    words = [w for w in re.split(r"[\s@._-]+", name or "") if w and w[0].isalpha()]
    return ("".join(w[0] for w in words[:2]) or "?").upper()


def _luminance(hex_color: str) -> float:
    """WCAG relative luminance of '#rrggbb'."""
    ch = [int(hex_color[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    lin = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in ch]
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]


def _avatar_color(uid: int | None) -> str:
    """The person's palette color, readable under white initials."""
    return _readable(PALETTE[(uid or 0) % len(PALETTE)])


def _readable(color: str) -> str:
    """A color darkened step by step until white text on it reaches 4.5:1 (WCAG AA).
    Light palette colors (green, orange) gave 2.2:1 before."""
    if not re.fullmatch(r"#[0-9a-fA-F]{6}", color or ""):
        color = PALETTE[0]
    rgb = [int(color[i:i + 2], 16) for i in (1, 3, 5)]
    while 1.05 / (_luminance(color) + 0.05) < 4.5:
        rgb = [round(c * 0.92) for c in rgb]
        color = "#{:02x}{:02x}{:02x}".format(*rgb)
    return color


UK_ALPHABET = "абвгґдеєжзиіїйклмнопрстуфхцчшщьюя"


def _uk_key(name: str) -> list[int]:
    """Sort key in the Ukrainian alphabet order (plain code points put Є, І, Ї, Ґ before А)."""
    return [UK_ALPHABET.index(ch) if ch in UK_ALPHABET else 100 + ord(ch) for ch in (name or "").lower()]


def _kid_colors(conn: sqlite3.Connection, uid: int) -> dict[int, str]:
    """{child_id: avatar color}: the child's own (solo) title first, else its first group; visible names before hidden."""
    color: dict[int, str] = {}
    for r in conn.execute(
            """SELECT tm.child_id, t.color FROM title_members tm JOIN titles t ON t.id=tm.title_id WHERE t.user_id=?
               ORDER BY t.hidden, (SELECT COUNT(*) FROM title_members x WHERE x.title_id=t.id), t.id""", (uid,)):
        color.setdefault(r["child_id"], _readable(r["color"] or PALETTE[0]))
    return color


def _lesson_counts(lessons, now: datetime) -> tuple[dict[int, int], dict[int, int]]:
    """({child: conducted lessons — counted in pay}, {child: lessons ahead}) — what deleting or hiding would touch."""
    conducted: dict[int, int] = {}
    ahead: dict[int, int] = {}
    for l in lessons:
        if l.confirmed:
            for m in l.paid_members():
                conducted[m.child_id] = conducted.get(m.child_id, 0) + 1
        if l.status != "cancelled" and l.start >= now:
            for m in l.members:
                ahead[m.child_id] = ahead.get(m.child_id, 0) + 1
    return conducted, ahead


def _listed_children(conn: sqlite3.Connection, uid: int) -> list[sqlite3.Row]:
    """The children in the «Учні» list: a visible calendar name, not in the archive."""
    return conn.execute(
        """SELECT c.* FROM children c WHERE c.user_id=? AND c.archived='' AND EXISTS (
             SELECT 1 FROM title_members tm JOIN titles t ON t.id=tm.title_id WHERE tm.child_id=c.id AND t.hidden=0)""",
        (uid,)).fetchall()


def _kid_choices(rows: list[dict]) -> list[dict]:
    """The «Об'єднати з…» list: children still in the «Учні» list (sent once per page as JSON)."""
    return [{"id": r["id"], "name": r["name"], "full": r["full_name"], "grade": r["grade"], "color": r["color"]}
            for r in rows]


def _when(start: datetime, today: date) -> str:
    """When the next lesson is: «сьогодні, 15:30», «завтра, 17:00», «чт 10.12, 17:00»."""
    d = start.date()
    day = ("сьогодні" if d == today else "завтра" if d == today + timedelta(days=1)
           else f"{WEEKDAYS[d.weekday()].lower()} {d:%d.%m}")
    return f"{day}, {start:%H:%M}"


def _dmy(value: object) -> str:
    """'2026-12-05' → '05.12.2026', the way dates are written everywhere else on the pages."""
    text = str(value or "")
    try:
        return date.fromisoformat(text[:10]).strftime("%d.%m.%Y")
    except ValueError:
        return text


def _plural(n: int, one: str, few: str, many: str) -> str:
    """Ukrainian plural forms: 1 дитина, 2 дитини, 5 дітей."""
    n = abs(int(n))
    if n % 10 == 1 and n % 100 != 11:
        return one
    if n % 10 in (2, 3, 4) and n % 100 not in (12, 13, 14):
        return few
    return many


def _parse_date(s: str) -> date | None:
    """A date from a form or the address. A browser turns a year typed as «26» into 0026: that is a typo, not a date —
    a lesson moved there would vanish from the schedule."""
    try:
        d = date.fromisoformat(s)
    except ValueError:
        return None
    return d if 2000 <= d.year < 2100 else None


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


async def _json_body(request: Request) -> dict:
    """The JSON object a page sent. Broken JSON, a list or a number is a bad request (400), not a crash."""
    try:
        body = await request.json()
    except ValueError:
        body = None
    if not isinstance(body, dict):
        raise BadRequest("Невірний запит")
    return body


def _int(value) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        raise BadRequest("Невірний номер") from None


def _flash(request: Request, url: str, msg: str) -> RedirectResponse:
    """Redirect with a one-time message kept in the session cookie. Not in the address: a link could then put
    any words of its own on our page («?msg=Ваш акаунт заблоковано, пишіть …»)."""
    if msg:
        request.session["flash"] = str(msg)[:500]
    return RedirectResponse(url, status_code=303)


def _pop_flash(request: Request) -> str:
    return request.session.pop("flash", "") if "flash" in request.session else ""




FORMULA_START = ("=", "+", "-", "@", "\t", "\r")


def _csv_text(value) -> str:
    """A text cell for a CSV that Excel / Google Sheets will open. Text that starts like a formula gets a leading
    apostrophe, so a name such as «=HYPERLINK(…)» shows as text instead of running (CSV formula injection).
    Only for text: numbers keep their minus sign."""
    s = str(value or "")
    return "'" + s if s.startswith(FORMULA_START) else s


def _report(row: sqlite3.Row | None) -> dict | None:
    if row is None:
        return None
    data = json.loads(row["summary"])
    data["ok"] = bool(row["ok"])
    data["created_at"] = row["created_at"]
    # created_at is written by SQLite datetime('now') — UTC; people are shown Kyiv time
    data["when"] = datetime.fromisoformat(row["created_at"]).replace(tzinfo=timezone.utc).astimezone(KYIV) \
        .strftime("%d.%m.%Y %H:%M")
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


def _subject_taken(conn: sqlite3.Connection, name: str, except_id: int = 0) -> bool:
    """«математика» is the same subject as «Математика» (SQLite NOCASE folds only Latin letters)."""
    key = name.casefold()
    return any(r["name"].casefold() == key for r in conn.execute("SELECT id, name FROM subjects WHERE id<>?",
                                                                 (except_id,)))


def _subject(raw) -> int | None:
    """Subject id from a form or JSON value; empty — automatic (title / teacher's main subject)."""
    text = str(raw or "").strip()
    return int(text) if text.isdigit() else None


def _reports(raw) -> dict[int, str] | None:
    """{"12": "text"} from the mark form → {12: "text"}; anything else (no reports sent) → None."""
    if not isinstance(raw, dict):
        return None
    return {int(k): str(v)[:2000] for k, v in list(raw.items())[:50] if str(k).isdigit()}


def _lesson_json(l) -> dict:
    prev = l.prev
    return {
        "event_id": l.event_id, "title": l.title, "status": l.status, "cancelled_by": l.cancelled_by,
        "late": l.late, "trial": l.trial, "topic": l.topic, "note": l.note, "group": l.is_group,
        "homework": l.homework, "next_plan": l.next_plan, "format": l.format_override or "",
        "subject": l.subject_override or "", "subject_name": l.subject, "title_subject": l.title_subject,
        "time": f"{l.start:%H:%M}–{l.end:%H:%M}", "date": f"{l.start:%d.%m}",
        "day": l.day.isoformat(), "minutes": round((l.end - l.start).total_seconds() / 60),
        "source": l.source, "series": bool(l.series), "origin": l.origin,
        "members": [{"id": m.child_id, "name": m.name, "absent": m.absent, "absent_late": m.absent_late,
                     "report": m.report} for m in l.members],
        "prev": {"date": f"{prev.start:%d.%m}", "topic": prev.topic, "homework": prev.homework,
                 "next_plan": prev.next_plan,
                 "reports": [{"name": m.name, "report": m.report} for m in prev.reports]} if prev else None,
    }


def _contact_book(conn: sqlite3.Connection, user_id: int, child_ids) -> dict[int, dict]:
    """{child_id: {"name", "people"}} for the children that have contacts — for the «Зв'язатися» sheet.
    Only `user_id`'s own children: an id of another teacher's child is ignored, whatever the caller passes."""
    ids = sorted({int(i) for i in child_ids})
    book = {}
    for i in range(0, len(ids), 500):
        part = ids[i:i + 500]
        for r in conn.execute(f"SELECT id, name, full_name, contacts FROM children WHERE id IN ({','.join('?' * len(part))})"
                              " AND user_id=? AND contacts<>'[]'", (*part, user_id)):
            people = contacts.people(contacts.load(r["contacts"]))
            if people:
                book[r["id"]] = {"name": r["full_name"] or r["name"], "people": people}
    return book
