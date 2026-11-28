"""Вебзастосунок «Журнал уроків»."""
from __future__ import annotations

import csv
import io
import json
import logging
import secrets
import sqlite3
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlparse

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.sessions import SessionMiddleware

from . import crypto, google, jobs
from .config import DEFAULT_RATE_GRP, DEFAULT_RATE_IND, Settings, load_settings
from .db import connect, init_db, tx
from .ledger import (
    CANCELLED_BY, MONTHS, MONTHS_GEN, PALETTE, WEEKDAYS, add_months, canonical_title_id,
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
    templates.env.filters["hours"] = fmt_hours
    templates.env.filters["money"] = fmt_money
    templates.env.globals.update(MONTHS=MONTHS, MONTHS_GEN=MONTHS_GEN, WEEKDAYS=WEEKDAYS,
                                 CANCELLED_BY=CANCELLED_BY, PALETTE=PALETTE, DEMO=settings.demo)
    base_origin = "{0.scheme}://{0.netloc}".format(urlparse(settings.base_url))

    def db() -> sqlite3.Connection:
        return connect(settings.db_path)

    # --- службове ---------------------------------------------------------------
    @app.middleware("http")
    async def same_origin(request: Request, call_next):
        if request.method == "POST":
            origin = request.headers.get("origin")
            if origin and origin != base_origin and not origin.startswith("http://localhost"):
                return JSONResponse({"error": "Невірне джерело запиту"}, status_code=403)
        return await call_next(request)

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
        as_uid = request.session.get("as_uid")
        if as_uid and viewer["role"] == "admin":
            owner = conn.execute("SELECT * FROM users WHERE id=?", (as_uid,)).fetchone() or viewer
        return Ctx(viewer, owner)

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
        return render(request, "login.html", None, error=error)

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
        if not info.get("email_verified", True) or not email:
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
        return RedirectResponse("/" if user["calendar_id"] else "/settings", status_code=303)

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
            days: dict[date, list] = {}
            for i in range((end - start).days):
                days[start + timedelta(days=i)] = []
            for lesson in lessons:
                days.setdefault(lesson.day, []).append(lesson)
            now = jobs.kyiv_now()
            todays = load_lessons(conn, c.owner, today, today + timedelta(days=1))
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
            editable(c)
            exists = conn.execute("SELECT 1 FROM events WHERE user_id=? AND event_id=?",
                                  (c.owner["id"], body.get("event_id", ""))).fetchone()
            if not exists:
                return JSONResponse({"error": "Урок не знайдено"}, status_code=404)
            status = body.get("status") or None
            try:
                with tx(conn):
                    save_mark(conn, c.owner["id"], body["event_id"], status=status,
                              cancelled_by=body.get("cancelled_by"), late=bool(body.get("late")),
                              trial=bool(body.get("trial")), topic=str(body.get("topic", ""))[:500],
                              note=str(body.get("note", ""))[:2000],
                              absent_child_ids=[int(x) for x in body.get("absent", [])])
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
            return render(request, "students.html", c, titles=titles, aliases=aliases, members=members,
                          children=children, show_hidden=bool(hidden))
        finally:
            conn.close()

    @app.post("/api/title/{title_id}")
    async def api_title(request: Request, title_id: int):
        body = await request.json()
        conn = db()
        try:
            c = ctx(request, conn)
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
                for f in ("full_name", "grade", "name"):
                    if f in body:
                        val = " ".join(str(body[f]).split())[:200]
                        if f == "name" and not val:
                            continue
                        conn.execute(f"UPDATE children SET {f}=? WHERE id=?", (val, child_id))
            return {"ok": True}
        finally:
            conn.close()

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
            return render(request, "month.html", c, rep=rep, y=y, m=m,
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

    # --- налаштування ---------------------------------------------------------------
    @app.get("/settings", response_class=HTMLResponse)
    def settings_page(request: Request, warn: str = "", msg: str = ""):
        conn = db()
        try:
            c = ctx(request, conn)
            calendars, cal_error = [], ""
            client = jobs.client_for(settings, c.owner)
            if client:
                try:
                    calendars = sorted(client.calendars(), key=lambda x: (not x.get("primary"), x.get("summary", "")))
                except google.GoogleError as e:
                    cal_error = str(e)
            else:
                cal_error = "Немає доступу до Google — увійдіть ще раз."
            return render(request, "settings.html", c, calendars=calendars, cal_error=cal_error, warn=warn, msg=msg)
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
                    cal_id = str(form.get("calendar_id", ""))
                    conn.execute("UPDATE users SET calendar_id=?, calendar_name=?, last_cal_sync=NULL WHERE id=?",
                                 (cal_id or None, str(form.get("calendar_name_" + cal_id, ""))[:200], uid))
                elif action == "sheet_link":
                    sid = jobs.parse_sheet_id(str(form.get("sheet_url", "")))
                    if not sid:
                        msg = "Не схоже на посилання на Google Таблицю"
                    else:
                        conn.execute("UPDATE users SET sheet_id=? WHERE id=?", (sid, uid))
                elif action == "sheet_unlink":
                    conn.execute("UPDATE users SET sheet_id=NULL WHERE id=?", (uid,))
                elif action == "rates":
                    if not c.is_admin:
                        raise Forbidden("Ставки змінюють адміністратори")
                    ri, rg = _num(form.get("rate_ind")), _num(form.get("rate_grp"))
                    if ri is None or rg is None:
                        msg = "Ставка має бути числом"
                    else:
                        conn.execute("UPDATE users SET rate_ind=?, rate_grp=? WHERE id=?", (ri, rg, uid))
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
    @app.get("/admin", response_class=HTMLResponse)
    def admin(request: Request, msg: str = ""):
        conn = db()
        try:
            c = ctx(request, conn)
            if not c.is_admin:
                raise Forbidden()
            today = jobs.kyiv_now().date()
            y, m = today.year, today.month
            start, end = month_bounds(y, m)
            users = conn.execute("SELECT * FROM users ORDER BY name COLLATE NOCASE, email").fetchall()
            rows = []
            for u in users:
                rep = month_report(load_lessons(conn, u, start, end), y, m)
                last = conn.execute("SELECT * FROM sync_log WHERE user_id=? AND kind='sheet' ORDER BY id DESC LIMIT 1",
                                    (u["id"],)).fetchone()
                rows.append({"u": u, "rep": rep, "last": _report(last)})
            allow = conn.execute("SELECT * FROM allowlist ORDER BY email").fetchall()
            return render(request, "admin.html", c, rows=rows, allow=allow, msg=msg,
                          env_admins=sorted(settings.admin_emails), y=y, m=m)
        finally:
            conn.close()

    @app.post("/admin")
    async def admin_save(request: Request):
        form = await request.form()
        conn = db()
        try:
            c = ctx(request, conn)
            if not c.is_admin:
                raise Forbidden()
            action = form.get("action")
            email = str(form.get("email", "")).strip().lower()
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
                    uid = int(form.get("user_id", 0))
                    ri, rg = _num(form.get("rate_ind")), _num(form.get("rate_grp"))
                    if ri is not None and rg is not None:
                        conn.execute("UPDATE users SET rate_ind=?, rate_grp=? WHERE id=?", (ri, rg, uid))
        finally:
            conn.close()
        return RedirectResponse("/admin?msg=" + _q(msg), status_code=303)

    @app.post("/admin/view")
    async def admin_view(request: Request):
        form = await request.form()
        conn = db()
        try:
            c = ctx(request, conn)
            if not c.is_admin:
                raise Forbidden()
            uid = int(form.get("user_id", 0) or 0)
            if uid and uid != c.viewer["id"]:
                request.session["as_uid"] = uid
            else:
                request.session.pop("as_uid", None)
        finally:
            conn.close()
        return RedirectResponse("/" if form.get("user_id") else "/admin", status_code=303)

    @app.get("/healthz")
    def healthz():
        return {"ok": True}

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
    return {
        "event_id": l.event_id, "title": l.title, "status": l.status, "cancelled_by": l.cancelled_by,
        "late": l.late, "trial": l.trial, "topic": l.topic, "note": l.note, "group": l.is_group,
        "time": f"{l.start:%H:%M}–{l.end:%H:%M}", "date": f"{l.start:%d.%m}",
        "members": [{"id": m.child_id, "name": m.name, "absent": m.absent} for m in l.members],
    }
