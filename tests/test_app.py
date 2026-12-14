import re
import json
import logging
from base64 import b64encode
from datetime import date

import pytest
from fastapi.testclient import TestClient
from itsdangerous import TimestampSigner

from tutorledger.fake_google import FakeSheets
from test_sheets import ev
from tutorledger.app import create_app
from tutorledger.calendar_sync import sync_calendar
from tutorledger.config import Settings
from tutorledger.db import connect, init_db

SECRET = "test-secret"


def login_cookie(uid: int) -> str:
    data = b64encode(json.dumps({"uid": uid}).encode())
    return TimestampSigner(SECRET).sign(data).decode()


def login_as(client, uid: int) -> None:
    # The server refreshes the cookie itself (device session), so drop the old one to avoid two identical cookies in the jar.
    client.cookies.clear()
    client.cookies.set("tl_session", login_cookie(uid))


@pytest.fixture
def client(tmp_path):
    settings = Settings(base_url="http://testserver", google_client_id="x", google_client_secret="y",
                        secret_key=SECRET, admin_emails={"boss@example.com"}, data_dir=tmp_path)
    init_db(settings.db_path)
    conn = connect(settings.db_path)
    conn.execute("INSERT INTO users(email, name, role, calendar_id, last_cal_sync) "
                 "VALUES ('boss@example.com','Адмін','admin','cal1', datetime('now'))")
    conn.execute("INSERT INTO users(email, name, calendar_id, last_cal_sync) "
                 "VALUES ('t@example.com','Людмила','cal1', datetime('now'))")
    conn.execute("INSERT INTO allowlist(email) VALUES ('t@example.com')")
    g = FakeSheets()
    g.event_list = [ev("e1", "Анна 8 клас", 3, 15), ev("e2", "Дарина та Влада", 4, 16, 90),
                    ev("e3", "Ірина (1,5 год)", 5, 17)]
    tutor = conn.execute("SELECT * FROM users WHERE id=2").fetchone()
    sync_calendar(conn, tutor, g, date(2026, 11, 28))
    conn.close()
    c = TestClient(create_app(settings))
    c.cookies.set("tl_session", login_cookie(2))
    return c


def test_requires_login(tmp_path, client):
    anon = TestClient(client.app)
    r = anon.get("/", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login"
    assert anon.get("/login").status_code == 200


def test_pages_render(client):
    for url in ["/?d=2026-11-03", "/?view=month&d=2026-11-01", "/students", "/month?y=2026&m=11",
                "/sheet", "/settings", "/students/child/1"]:
        r = client.get(url)
        assert r.status_code == 200, url
    week = client.get("/?d=2026-11-03").text
    assert "Анна 8 клас" in week and "Дарина та Влада" in week
    assert client.get("/admin").status_code == 403


def test_mark_and_month(client):
    r = client.post("/api/mark", json={"event_id": "e2", "status": "done", "absent": [3], "topic": "Рівняння"})
    assert r.status_code == 200, r.text
    r = client.post("/api/mark", json={"event_id": "e1", "status": "cancelled"})
    assert r.status_code == 400  # who cancelled must be given
    r = client.post("/api/mark", json={"event_id": "e1", "status": "cancelled", "cancelled_by": "tutor", "late": True})
    assert r.status_code == 200
    page = client.get("/month?y=2026&m=11").text
    assert "375" in page  # the second child absent: the first came alone → individual, 1.5 h × 250
    page = client.get("/month?y=2026&m=11").text
    assert "інд. (з групи «" in page and "Скопіювати" in page and "Завантажити CSV" not in page
    data = json.loads(page.split('id="month-data">')[1].split("</script>")[0])
    darina = [r for r in data["rows"] if r["name"] == "Дарина"]
    assert len(darina) == 1 and darina[0].pop("kind").startswith("інд. (з групи «")
    assert darina == [{"child": 2, "name": "Дарина", "grade": "", "dates": [4], "late": [], "hours": 1.5, "amount": 375}]


def test_solo_lesson_shows_as_individual(client):
    # the second child of the pair absent: the first came alone — the card says so, the child page counts it as individual
    assert client.post("/api/mark", json={"event_id": "e2", "status": "done", "absent": [3]}).status_code == 200
    page = client.get("/?d=2026-11-04").text
    assert "як інд." in page and 'id="solo-hint"' in page
    child = client.get("/students/child/2?p=2026-11").text
    assert "1,5 год · інд." in child and "1,5 год · група" not in child
    # both came — a pair again
    assert client.post("/api/mark", json={"event_id": "e2", "status": "done", "absent": []}).status_code == 200
    assert "як інд." not in client.get("/?d=2026-11-04").text
    assert "1,5 год · група" in client.get("/students/child/2?p=2026-11").text


def test_students_edit(client):
    r = client.post("/api/child/1", json={"full_name": "Демченко Анна Петрівна", "grade": "8"})
    assert r.status_code == 200
    assert "Демченко Анна Петрівна" in client.get("/students/titles").text
    r = client.post("/api/title/1", json={"price": "300"})
    assert r.status_code == 403            # per-student price is set by the admin
    r = client.post("/api/title/1", json={"color": "#123456", "meet_url": "https://meet.google.com/x",
                                          "board_url": "https://miro.com/app/board/1", "format": "online"})
    assert r.status_code == 200
    assert client.post("/api/title/1", json={"meet_url": "javascript:alert(1)"}).status_code == 400
    week = client.get("/?d=2026-11-03").text
    assert "https://miro.com/app/board/1" in week and "Онлайн" in week
    login_as(client, 1)
    assert client.post("/api/admin/title-price", json={"title_id": 1, "user_id": 2, "price": "300"}).status_code == 200
    login_as(client, 2)
    assert "300" in client.get("/?d=2026-11-03").text


def test_admin_can_edit_teacher_journal(client):
    login_as(client, 1)
    assert client.get("/admin").status_code == 200
    r = client.post("/admin/view", data={"user_id": "2"}, follow_redirects=False)
    assert r.status_code == 303
    assert "Ви редагуєте як адміністратор" in client.get("/?d=2026-11-03").text
    r = client.post("/api/mark", json={"event_id": "e1", "status": "done"})
    assert r.status_code == 200                       # an admin can mark lessons in a teacher's journal
    r = client.post("/api/child/2", json={"full_name": "Петренко Дарина Олегівна"})
    assert r.status_code == 200
    r = client.post("/admin", data={"action": "allow", "email": "new@gmail.com", "role": "tutor",
                                    "back": "/admin/access"}, follow_redirects=False)
    assert r.status_code == 303
    assert "new@gmail.com" in client.get("/admin/access").text


def test_foreign_origin_rejected(client):
    r = client.post("/api/mark", json={"event_id": "e1", "status": "done"}, headers={"Origin": "https://evil.example"})
    assert r.status_code == 403


def test_lesson_fields_and_late_cancel(client):
    r = client.post("/api/mark", json={"event_id": "e2", "status": "done", "absent": [3], "absent_late": [3],
                                       "topic": "Рівняння", "homework": "№ 12–15", "next_plan": "Системи"})
    assert r.status_code == 200, r.text
    month = client.get("/month?y=2026&m=11").text
    assert "пізні скасування" in month           # Влада cancelled late — paid
    r = client.post("/api/mark", json={"event_id": "e1", "status": "cancelled", "cancelled_by": "parents", "late": True})
    assert r.status_code == 200
    assert "оплачується" in client.get("/?d=2026-11-03").text
    child = client.get("/students/child/2").text   # Дарина
    assert "№ 12–15" in child and "Системи" in child


def test_trial_status(client):
    r = client.post("/api/child/1", json={"status": "trial", "contacts": [{"who": "Мама", "phone": "050 000 0000"}],
                                          "goals": "НМТ"})
    assert r.status_code == 200
    page = client.get("/students/child/1").text
    assert "Став постійним учнем" in page and "050 000 0000" in page
    assert client.post("/api/child/1", json={"status": "regular"}).status_code == 200
    assert "Став постійним учнем" not in client.get("/students/child/1").text


def test_admin_rates_payouts_details(client, tmp_path):
    client.post("/api/mark", json={"event_id": "e1", "status": "done"})
    login_as(client, 1)
    r = client.post("/admin", data={"action": "rates", "user_id": "2", "rate_ind": "300", "rate_grp": "150",
                                    "share_pct": "40"}, follow_redirects=False)
    assert r.status_code == 303
    page = client.get("/admin/teacher/2?y=2026&m=11").text
    assert "не виплачено" in page                 # 1 done lesson × 300
    client.post("/admin", data={"action": "payout", "user_id": "2", "ym": "2026-11", "amount": "300",
                                "paid_on": "2026-11-30", "method": "картка"})
    page = client.get("/admin/teacher/2?y=2026&m=11").text
    assert "виплачено" in page and "30.11.2026" in page   # dates as everywhere else, not 2026-11-30
    client.post("/admin", data={"action": "details", "user_id": "2", "recipient": "Тест Вчитель",
                                "iban": "UA213223130000026007233566001", "card": "4441111122223333"})
    page = client.get("/admin/teacher/2").text
    assert "•••• 3333" in page
    assert "4441111122223333" not in page and "UA213223130000026007233566001" not in page   # not even in the form
    # the form sends the numbers empty: they stay as saved, the name changes
    client.post("/admin", data={"action": "details", "user_id": "2", "recipient": "Тест Вчитель ФОП",
                                "iban": "", "card": " ", "bank": "Банк"})
    page = client.get("/admin/teacher/2").text
    assert "Тест Вчитель ФОП" in page and "•••• 3333" in page and "•••• 6001" in page
    client.post("/admin", data={"action": "details", "user_id": "2", "recipient": "Тест Вчитель ФОП",
                                "iban": "", "card": "5555666677778888"})
    assert "•••• 8888" in client.get("/admin/teacher/2").text
    raw = b"".join(f.read_bytes() for f in tmp_path.glob("tutorledger.sqlite3*"))  # including the WAL
    assert b"4441111122223333" not in raw          # stored encrypted only
    stats_page = client.get("/admin?y=2026&m=11").text
    assert "Коли зайнятий центр" in stats_page and "500" in stats_page   # 300 / (1 − 0.4) = 500 from parents
    # a teacher cannot see admin pages or payout details
    login_as(client, 2)
    assert client.get("/admin/teacher/2").status_code == 403
    assert "виплачено" in client.get("/month?y=2026&m=11").text
    login_as(client, 1)
    client.post("/admin", data={"action": "details_clear", "user_id": "2"})
    page = client.get("/admin/teacher/2").text
    assert "•••• 8888" not in page and "Додати реквізити" in page


def test_pwa_assets(client):
    r = client.get("/sw.js")
    assert r.status_code == 200 and r.headers["service-worker-allowed"] == "/"
    assert client.get("/offline").status_code == 200
    assert client.get("/static/manifest.json").json()["display"] == "standalone"


def test_admin_switcher_on_schedule(client, tmp_path):
    conn = connect(tmp_path / "tutorledger.sqlite3")
    conn.execute("UPDATE users SET calendar_id=NULL WHERE id=1")   # an admin without lessons of their own
    conn.close()
    login_as(client, 1)
    page = client.get("/?d=2026-11-03").text
    assert 'id="journal-of"' in page and "Анна 8 клас" in page        # the teacher's journal right away
    r = client.post("/admin/view", data={"user_id": "0", "next": "/students"}, follow_redirects=False)
    assert r.headers["location"] == "/students"
    assert "Анна 8 клас" not in client.get("/?d=2026-11-03").text     # now «Мій журнал»
    r = client.post("/admin/view", data={"user_id": "2", "next": "https://evil.example"}, follow_redirects=False)
    assert r.headers["location"] == "/"
    assert 'id="journal-of"' not in client.get("/admin").text


def test_match_page(client, tmp_path):
    conn = connect(tmp_path / "tutorledger.sqlite3")
    conn.execute("UPDATE users SET sheet_id='s1' WHERE id=2")
    conn.executemany("INSERT INTO sheet_roster(user_id, pib, grade) VALUES (2,?,?)",
                     [("Демченко Анна Петрівна", "8"), ("Шевченко Ірина Василівна", "11"), ("Петренко Дарина Олегівна", "9")])
    conn.close()
    page = client.get("/students/match").text
    assert "Демченко Анна Петрівна" in page and "немає рядка" in page
    r = client.post("/students/match", data={"action": "auto"}, follow_redirects=False)
    assert r.headers["location"] == "/students/match"      # the message travels in the session, not the URL
    page = client.get("/students/match").text
    assert "Підібрано" in page
    assert "Підібрано" not in client.get("/students/match").text   # shown once
    assert "авто — перевірте" in page                     # Анна 8 клас, Ірина, Дарина
    r = client.post("/students/match", data={"action": "save", "pib_3": "", "pibx_3": "Коваль Влада Ігорівна", "grade_3": "9"},
                    follow_redirects=False)
    assert r.status_code == 303
    assert "Коваль Влада Ігорівна (вписано вручну)" in client.get("/students/match").text


def test_admin_marks_keep_teacher_notes(client):
    client.post("/api/mark", json={"event_id": "e1", "status": None, "topic": "Дроби", "homework": "№1"})
    login_as(client, 1)
    client.post("/admin/view", data={"user_id": "2"})
    page = client.get("/?d=2026-11-03").text
    assert 'data-act="done"' in page and 'data-act="cancel"' in page
    r = client.post("/api/mark", json={"event_id": "e1", "status": "cancelled", "cancelled_by": "parents", "late": True,
                                       "topic": "Дроби", "homework": "№1"})
    assert r.status_code == 200, r.text
    page = client.get("/?d=2026-11-03").text
    assert "скасував адмін" in page
    assert client.post("/api/mark", json={"event_id": "e1", "status": None, "topic": "Дроби",
                                          "homework": "№1"}).status_code == 200
    # the teacher's topic and homework are kept
    login_as(client, 2)
    week = client.get("/?d=2026-11-03").text
    assert "Дроби" in week and "№1" in week and "скасував адмін" not in week


def test_setup_and_calendar_privacy(client, monkeypatch):
    from tutorledger import jobs
    g = FakeSheets()
    g.calendars_list = [
        {"id": "me", "summary": "Особистий", "primary": True, "accessRole": "owner"},
        {"id": "cal1", "summary": "Пані Людмила - вчитель математики", "accessRole": "writer"},
    ]
    monkeypatch.setattr(jobs, "client_for", lambda settings, user: g)
    page = client.get("/setup").text
    assert "Пані Людмила - вчитель математики" in page and "схоже, ваш" in page
    r = client.post("/setup", data={"calendar_id": "cal1", "calendar_name_cal1": "Пані Людмила - вчитель математики",
                                    "sheet_url": "https://docs.google.com/spreadsheets/d/abcdefghijklmnopqrstuvwxyz123/edit"},
                    follow_redirects=False)
    assert r.headers["location"] == "/"
    # in a teacher's settings an admin sees only the chosen calendar's name, not the list of personal ones
    client.cookies.clear()
    login_as(client, 1)
    client.post("/admin/view", data={"user_id": "2"})
    s = client.get("/settings").text
    assert "Пані Людмила - вчитель математики" in s and "Особистий" not in s and 'type="checkbox" name="calendar_id"' not in s


def test_children_count_ignores_non_lessons(client, tmp_path, monkeypatch):
    from datetime import datetime
    from tutorledger import jobs
    from tutorledger.calendar_sync import sync_calendar
    from tutorledger.config import KYIV
    # the page counts the current month, and the events are in November 2026
    monkeypatch.setattr(jobs, "kyiv_now", lambda: datetime(2026, 11, 28, 12, 0, tzinfo=KYIV))
    conn = connect(tmp_path / "tutorledger.sqlite3")
    g = FakeSheets()
    g.event_list = [ev("e1", "Анна 8 клас", 3, 15), ev("e2", "Дарина та Влада", 4, 16, 90),
                    ev("e3", "Ірина (1,5 год)", 5, 17), ev("x1", "Манікюр", 6, 12), ev("x2", "Екзамен", 7, 10)]
    sync_calendar(conn, conn.execute("SELECT * FROM users WHERE id=2").fetchone(), g, date(2026, 11, 28))
    conn.execute("UPDATE children SET full_name='Демченко Анна Петрівна' WHERE name='Анна 8 клас'")
    conn.execute("UPDATE users SET sheet_id='s1' WHERE id=2")
    conn.execute("INSERT INTO sheet_roster(user_id, pib, grade) VALUES (2, 'Шевченко Ірина Василівна', '11')")
    conn.close()
    client.post("/api/mark", json={"event_id": "e2", "status": "done"})    # Дарина and Влада — done
    page = client.get("/students/titles").text
    assert "3 дитини" in page and "3 назви" in page    # students: Анна, Дарина, Влада; not matched: Ірина, Манікюр, Екзамен
    match = client.get("/students/match").text
    assert "Схоже, не уроки" in match and "Манікюр" in match
    import re
    ids = re.findall(r'name="hide_ids" value="(\d+)"', match)
    assert len(ids) == 2                         # Манікюр and Екзамен; Ірина looks like a sheet row — not here
    client.post("/students/match", data={"action": "hide_selected", "hide_ids": ids})
    assert "1 назва" in client.get("/students/titles").text   # only Ірина is left
    login_as(client, 1)
    admin = client.get("/admin?y=2026&m=11").text
    assert "Дітей цього місяця" in admin


def test_privacy_is_public(tmp_path, client):
    client.cookies.clear()
    r = client.get("/privacy", follow_redirects=False)
    assert r.status_code == 200 and "Політика конфіденційності" in r.text
    assert 'href="/privacy"' in client.get("/login").text


def test_foreign_origin_rejected_and_headers(client):
    for origin in ("https://evil.example", "http://localhost.evil.example"):
        r = client.post("/api/mark", json={"event_id": "x"}, headers={"Origin": origin})
        assert r.status_code == 403
    r = client.get("/login")
    assert r.headers["X-Frame-Options"] == "DENY"
    assert r.headers["X-Content-Type-Options"] == "nosniff"
    assert "frame-ancestors 'none'" in r.headers["Content-Security-Policy"]


def test_admin_view_next_stays_on_site(tmp_path, client):
    conn = connect(tmp_path / "tutorledger.sqlite3")
    conn.execute("UPDATE users SET role='admin' WHERE id=2")
    conn.close()
    for bad in ("//evil.com", "/\\evil.com", "https://evil.com"):
        r = client.post("/admin/view", data={"user_id": "0", "next": bad}, follow_redirects=False)
        assert r.headers["location"] == "/"


def test_hide_non_lesson_title_with_comma(client, tmp_path):
    """«Пані Марія, день народження» — two "children" and no real students: the whole title is hidden.
    A real group with a student who has a full name is not hidden."""
    from tutorledger.ledger import find_or_create_child
    conn = connect(tmp_path / "tutorledger.sqlite3")
    conn.execute("INSERT INTO titles(user_id, title_key, title) VALUES (2, 'bday', 'Пані Марія, день народження')")
    tid = conn.execute("SELECT id FROM titles WHERE title_key='bday'").fetchone()[0]
    a, b = find_or_create_child(conn, 2, "Пані Марія"), find_or_create_child(conn, 2, "день народження")
    conn.executemany("INSERT INTO title_members(title_id, child_id, position) VALUES (?,?,?)", [(tid, a, 1), (tid, b, 2)])
    real = find_or_create_child(conn, 2, "Соломія")
    conn.execute("UPDATE children SET full_name='Руденко Соломія Іванівна' WHERE id=?", (real,))
    conn.execute("INSERT INTO titles(user_id, title_key, title) VALUES (2, 'grp', 'Соломія, Пані Марія')")
    gid = conn.execute("SELECT id FROM titles WHERE title_key='grp'").fetchone()[0]
    conn.executemany("INSERT INTO title_members(title_id, child_id, position) VALUES (?,?,?)", [(gid, real, 1), (gid, a, 2)])
    conn.close()
    r = client.post("/students/match", data={"action": "hide_selected", "hide_ids": [str(b)]}, follow_redirects=False)
    assert r.status_code == 303
    conn = connect(tmp_path / "tutorledger.sqlite3")
    assert conn.execute("SELECT hidden FROM titles WHERE id=?", (tid,)).fetchone()[0] == 1
    conn.close()
    client.post("/students/match", data={"action": f"hide:{a}"})
    conn = connect(tmp_path / "tutorledger.sqlite3")
    assert conn.execute("SELECT hidden FROM titles WHERE id=?", (gid,)).fetchone()[0] == 0   # a real student is there
    conn.close()


def test_sheet_history_shows_five_and_hides_older(client, tmp_path):
    conn = connect(tmp_path / "tutorledger.sqlite3")
    for i in range(8):
        conn.execute("INSERT INTO sync_log(user_id, kind, trigger, created_at, ok, summary) VALUES "
                     "(2, 'sheet', 'manual', ?, 1, '{\"months\": [], \"problems\": []}')",
                     (f"2026-11-{10 + i:02d} 21:14:40",))
    page = client.get("/sheet").text
    assert page.count('class="report ok"') == 8
    head, older = page.split('<details class="more">')
    assert head.count('class="report ok"') == 5 and "Показати старіші (3)" in older
    assert "17.11.2026 23:14" in head and "UTC" not in page          # Kyiv time, not UTC


def test_sheet_planned_option_has_a_short_label_and_a_hint(client, tmp_path):
    conn = connect(tmp_path / "tutorledger.sqlite3")
    conn.execute("UPDATE users SET sheet_id='sheet1' WHERE id=2")
    conn.close()
    page = client.get("/sheet").text
    assert "Записувати й заплановані уроки</label>" in page                  # the long text is not in the label
    assert 'data-toggle="planned-hint"' in page and '<p class="info-hint small" id="planned-hint" hidden>' in page


def test_avatar_colors_are_readable():
    from tutorledger.app import _avatar_color, _luminance
    from tutorledger.ledger import PALETTE
    for uid in range(len(PALETTE)):
        color = _avatar_color(uid)
        assert 1.05 / (_luminance(color) + 0.05) >= 4.5, color     # white initials, WCAG AA


def test_theme_choice_is_remembered_per_device(client):
    page = client.get("/settings").text
    assert '<html lang="uk">' in page and 'value="auto" checked' in page          # default — follow the system
    client.cookies.set("tl_theme", "dark")
    page = client.get("/settings").text
    assert '<html lang="uk" data-theme="dark">' in page and 'value="dark" checked' in page
    assert 'data-theme="dark"' in client.get("/login").text                      # also on the sign-in page
    client.cookies.set("tl_theme", "pink")
    assert "data-theme" not in client.get("/settings").text.split("<head>")[0]   # unknown values are ignored


def test_heat_view_counts_lessons_per_week():
    from tutorledger.stats import HEAT_HOURS, heat_view
    heat = [[0] * len(HEAT_HOURS) for _ in range(7)]
    heat[0][HEAT_HOURS.index(15)] = 5        # November 2026: five Mondays — one lesson every Monday at 15:00
    heat[4][HEAT_HOURS.index(17)] = 3        # four Fridays, three lessons → ≈0.8 per week
    hv = heat_view(heat, 2026, 11)
    mon15 = next(x for x in hv["cells"] if x["row"] == 2 and x["col"] == HEAT_HOURS.index(15) + 2)
    fri17 = next(x for x in hv["cells"] if x["row"] == 6 and x["col"] == HEAT_HOURS.index(17) + 2)
    assert mon15["label"] == "1" and mon15["a"] == 1 and "5 ур. за листопад" in mon15["tip"]
    assert fri17["label"] == "0,8" and fri17["tip"].startswith("≈0,8 ур. на тиждень")
    assert hv["insight"].startswith("Найбільше уроків у понеділок — у середньому 1 за день")
    assert hv["totals"][4]["label"] == "0,8" and hv["top"] == "1"
    # on a phone the grid turns: days are columns
    assert (mon15["prow"], mon15["pcol"]) == (HEAT_HOURS.index(15) + 2, 2)


def test_admin_load_page_and_teacher_grid(client, tmp_path):
    from tutorledger.ledger import load_lessons, month_bounds
    from tutorledger.stats import teacher_grid
    assert client.get("/admin/load").status_code == 403                    # not for teachers
    client.post("/api/mark", json={"event_id": "e1", "status": "done"})
    client.post("/api/mark", json={"event_id": "e2", "status": "cancelled", "cancelled_by": "parents", "late": True})
    conn = connect(tmp_path / "tutorledger.sqlite3")
    tutor = conn.execute("SELECT * FROM users WHERE id=2").fetchone()
    start, end = month_bounds(2026, 11)
    g = teacher_grid(load_lessons(conn, tutor, start, end), 2026, 11, date(2026, 11, 4))
    cells = {r["name"]: [c for c in r["cells"] if c] for r in g["rows"]}
    assert cells["Анна 8 клас"][0]["cls"] == "ind done" and cells["Анна 8 клас"][0]["label"] == "1"
    assert "grp" in cells["Дарина"][0]["cls"] and "late" in cells["Дарина"][0]["cls"]   # late cancellation by the family — paid
    assert "planned" in cells["Ірина"][0]["cls"] and cells["Ірина"][0]["label"] == "1,5"
    assert g["day_total"][2] == "1" and g["days"][3]["today"]
    # what the parents pay: rate / (1 − share) per hour per child; default 250/150 with a 50% share → 500/300
    rows = {r["name"]: r for r in g["rows"]}
    assert rows["Анна 8 клас"]["parent_amount"] == 500 and rows["Дарина"]["parent_amount"] == 450
    assert rows["Ірина"]["parent_amount"] == 0 and rows["Ірина"]["parent_planned"] == 750
    assert g["revenue"] == 1400 and g["school"] == 700 and g["revenue_planned"] == 750
    assert "Батьки, грн" not in client.get("/month?y=2026&m=11").text      # teachers never see parent sums
    login_as(client, 1)
    page = client.get("/admin/load?uid=2&y=2026&m=11").text
    assert 'class="lgrid"' in page and "Коли зайнятий вчитель" in page and "Людмила" in page
    assert "Батьки, грн" in page and "Оплата батьків" in page and "школі лишається 700 грн" in page


def test_admin_attention_rooms_payroll_and_log(client, tmp_path):
    from datetime import datetime
    from tutorledger.config import KYIV
    from tutorledger.stats import attention
    # the teacher marks: Анна done, then changes the topic
    client.post("/api/mark", json={"event_id": "e1", "status": "done"})
    client.post("/api/mark", json={"event_id": "e1", "status": "done", "topic": "Дроби"})
    client.post("/api/mark", json={"event_id": "e1", "status": "done", "topic": "Дроби"})      # no change — nothing written
    conn = connect(tmp_path / "tutorledger.sqlite3")
    log = conn.execute("SELECT what, changed_by FROM mark_log ORDER BY id").fetchall()
    assert [r["what"] for r in log] == ["статус", "тема"] and log[0]["changed_by"] == "t@example.com"
    # "needs attention" as of 30 November: Анна was done on the 3rd and has no more lessons → gone; Ірина is unmarked
    at = attention(conn, datetime(2026, 11, 30, 12, 0, tzinfo=KYIV))
    assert [x["name"] for x in at["gone"]] == ["Анна 8 клас"] and at["gone"][0]["days"] == 27
    assert at["unmarked"][0]["count"] == 2 and at["unmarked"][0]["oldest"] == date(2026, 11, 4)
    login_as(client, 1)
    page = client.get("/admin?y=2026&m=11").text
    assert "Потребує уваги" in page and "Кабінети" not in page
    csv_text = client.get("/admin/payroll.csv?y=2026&m=11").text
    assert csv_text.startswith("﻿Відомість ЗП — листопад 2026") and "Людмила;t@example.com" in csv_text
    log_page = client.get("/admin/log").text
    assert "Журнал змін" in log_page and "змінено: тема" in log_page and "Анна 8 клас" in log_page
    login_as(client, 2)
    assert client.get("/admin/log").status_code == 403 and client.get("/admin/payroll.csv").status_code == 403


def test_admin_scales_to_many_teachers(client, tmp_path):
    conn = connect(tmp_path / "tutorledger.sqlite3")
    for i in range(3, 16):                                   # 15 teachers in total
        conn.execute("INSERT INTO users(email, name, calendar_id) VALUES (?, ?, ?)", (f"t{i}@example.com", f"Вчитель {i:02d}", f"c{i}"))
    login_as(client, 1)
    page = client.get("/admin?y=2026&m=11&sort=unmarked").text
    assert 'id="t-search"' in page and '<option value="unmarked" selected>' in page
    assert page.count('class="t-more"') == 4                 # 14 teachers (an admin without lessons is not counted), 10 visible right away
    assert "Показати всіх (14)" in page
    load = client.get("/admin/load?uid=2&y=2026&m=11").text
    assert 'class="tpick"' in load and load.count("<option") >= 15   # one picker instead of 15 chips
    assert "Наступний вчитель" not in load and "з 15" not in load   # no arrows or counter under the month arrows
    log = client.get("/admin/log").text
    assert "Усі вчителі" in log


def test_busy_database_shows_friendly_page(client, monkeypatch):
    import sqlite3
    from tutorledger import sessions

    def locked(*a, **k):
        raise sqlite3.OperationalError("database is locked")
    monkeypatch.setattr(sessions, "check", locked)
    r = client.get("/month")
    assert r.status_code == 503 and "Сервер зараз зайнятий" in r.text and 'data-nav="reload"' in r.text
    assert r.headers["retry-after"] == "5" and "Internal Server Error" not in r.text
    r = client.post("/api/mark", json={"event_id": "e1", "status": "done"})
    assert r.status_code == 503 and "зайнятий" in r.json()["error"]
    r = client.post("/settings", data={"action": "sheet_unlink"})
    assert r.status_code == 503 and 'data-nav="back"' in r.text        # the form has to be sent again


def test_other_database_errors_are_not_hidden(client, monkeypatch):
    import sqlite3
    from tutorledger import sessions

    def broken(*a, **k):
        raise sqlite3.OperationalError("no such table: x")
    monkeypatch.setattr(sessions, "check", broken)
    with pytest.raises(sqlite3.OperationalError):
        client.get("/month")


def test_busy_database_during_google_login(client, monkeypatch):
    import sqlite3
    from contextlib import contextmanager
    import tutorledger.app as appmod
    from tutorledger import google

    monkeypatch.setattr(google, "exchange_code", lambda *a, **k: {"access_token": "x", "scope": " ".join(google.SCOPES)})
    monkeypatch.setattr(google, "userinfo", lambda token: {"email": "t@example.com", "email_verified": True, "name": "Л"})

    @contextmanager
    def locked_tx(conn):
        raise sqlite3.OperationalError("database is locked")
        yield
    monkeypatch.setattr(appmod, "tx", locked_tx)
    anon = TestClient(client.app)
    anon.cookies.set("tl_session", TimestampSigner(SECRET).sign(b64encode(json.dumps({"oauth_state": "s1"}).encode())).decode())
    r = anon.get("/auth/callback?code=c&state=s1")
    assert r.status_code == 503 and 'href="/auth/start"' in r.text          # not signed in — "sign in again" button
    signed = TestClient(client.app)                                         # already signed in on this device
    signed.cookies.set("tl_session", TimestampSigner(SECRET).sign(b64encode(json.dumps({"uid": 2, "oauth_state": "s2"}).encode())).decode())
    r = signed.get("/auth/callback?code=c&state=s2")
    assert r.status_code == 503 and "Відкрити журнал" in r.text and 'href="/auth/start"' not in r.text


def test_students_page_sends_merge_lists_once_and_gzipped(client):
    r = client.get("/students/titles")
    page = r.text
    assert r.headers.get("content-encoding") == "gzip"
    assert '<template id="merge-titles">' in page and '<template id="merge-children">' in page
    # each card's select carries only the placeholder; options are copied in when the card is opened
    for sel in re.findall(r'<select class="grow" data-c?merge [^>]*>(.*?)</select>', page, flags=re.S):
        assert sel.count("<option") == 1
    titles = re.search(r'<template id="merge-titles">(.*?)</template>', page, flags=re.S).group(1)
    assert titles.count("<option") == 3          # Анна 8 клас, Дарина та Влада, Ірина


def test_group_lesson_reports_per_child(client):
    # Дарина (2) and Влада (3) in one group: each gets their own report
    r = client.post("/api/mark", json={"event_id": "e2", "status": "done", "absent": [], "topic": "Рівняння",
                                       "reports": {"2": "Усі задачі правильно", "3": "Плутає знаки"}})
    assert r.status_code == 200, r.text
    assert "Усі задачі правильно" in client.get("/students/child/2").text
    child3 = client.get("/students/child/3").text
    assert "Плутає знаки" in child3 and "Усі задачі правильно" not in child3
    week = client.get("/?d=2026-11-04").text
    assert "Звіти про дітей (2)" in week
    assert '"report": "Плутає знаки"' in week          # the mark form gets it back
    # a quick mark without the form keeps the reports; an empty text removes one
    client.post("/api/mark", json={"event_id": "e2", "status": "done", "topic": "Рівняння"})
    assert "Плутає знаки" in client.get("/students/child/3").text
    client.post("/api/mark", json={"event_id": "e2", "status": "done", "topic": "Рівняння", "reports": {"3": " "}})
    assert "Плутає знаки" not in client.get("/students/child/3").text
    # a child of another teacher cannot be written to
    client.post("/api/mark", json={"event_id": "e2", "status": "done", "reports": {"999": "x"}})
    login_as(client, 1)
    log = client.get("/admin/log").text
    assert "звіти" in log


def test_change_log_folds_a_sitting_behind_a_button(client):
    for eid in ("e1", "e2", "e3"):
        client.post("/api/mark", json={"event_id": eid, "status": "done"})
    login_as(client, 1)
    log = client.get("/admin/log").text
    assert log.count('class="log-row log-batch"') == 1 and "3 зміни" in log and "Проведено · 3" in log
    assert "Показати всі (3)" in log and log.count('class="log-sub"') == 3
    client.post("/admin/view", data={"user_id": "2", "next": "/"})        # the admin opens the teacher's journal
    client.post("/api/mark", json={"event_id": "e1", "status": "cancelled", "cancelled_by": "student"})
    log = client.get("/admin/log").text   # the admin's change in that journal is a card of its own
    assert log.count('class="log-row log-batch"') == 1 and log.count('class="log-row"') == 1
    assert '<span class="chip">адмін</span>' in log


def test_update_notice_and_wal_kept_between_requests(client, tmp_path):
    (tmp_path / "notice.txt").write_text("Йде оновлення журналу.", encoding="utf-8")
    assert "Йде оновлення журналу." in client.get("/").text
    assert "Йде оновлення журналу." in client.get("/login").text
    (tmp_path / "notice.txt").unlink()
    assert "update-notice" not in client.get("/").text
    # the app holds a connection open, so a request does not checkpoint and delete the WAL (fsync + unlink each time)
    client.post("/api/mark", json={"event_id": "e1", "status": "done"})
    assert (tmp_path / "tutorledger.sqlite3-wal").exists()


def test_sqlite_commits_are_durable(client):
    # synchronous=FULL since the SSD: a commit that returned survives a power cut (NORMAL saved fsyncs on the flash)
    assert client.app.state.wal_keeper.execute("PRAGMA synchronous").fetchone()[0] == 2


def test_access_log_has_ip_and_path_without_query(client, caplog):
    caplog.set_level(logging.INFO, logger="tutorledger.access")
    client.get("/login?error=state&code=one-time-google-code")
    client.get("/static/app.css")
    client.get("/healthz")
    client.get("/sw.js")
    anon = TestClient(client.app)
    assert anon.post("/api/mark", content=b"x" * 2_000_000,
                     headers={"Content-Type": "application/json"}).status_code == 413
    lines = [r.getMessage() for r in caplog.records if r.name == "tutorledger.access"]
    assert len(lines) == 2, lines                       # assets, /healthz and /sw.js are not logged
    assert re.fullmatch(r"testclient GET /login 200 \d+ ms", lines[0])   # the query (sign-in code) never is
    assert re.fullmatch(r"testclient POST /api/mark 413 \d+ ms", lines[1])


def test_students_page_sends_children_for_the_picker_once(client):
    def picker():
        page = client.get("/students/titles").text
        assert "datalist" not in page and page.count('id="children-data"') == 1
        return {d["name"]: d for d in json.loads(
            re.search(r'<script[^>]* id="children-data">(.*?)</script>', page).group(1))}
    assert picker() == {}                       # calendar names alone are not students yet
    client.post("/api/mark", json={"event_id": "e2", "status": "done"})
    assert picker()["Влада"]["who"] == "без ПІБ"   # had a lesson — a real student, not identified yet
    client.post("/api/child/1", json={"full_name": "Демченко Анна Петрівна"})
    anna = picker()["Демченко Анна Петрівна"]
    assert anna["v"].startswith("s:") and anna["full"] == "Анна 8 клас"


def test_child_page_upcoming_history_by_month_and_show_more(client, monkeypatch):
    from datetime import datetime
    from tutorledger import jobs
    from tutorledger.config import KYIV
    conn = connect(client.app.state.wal_keeper.execute("PRAGMA database_list").fetchone()[2])
    # Анна (child 1): eight weekly lessons in Nov–Dec, «today» is 10 December
    for i, day in enumerate((3, 10, 17, 24)):
        conn.execute("INSERT INTO events(user_id, event_id, title, start_utc, end_utc) VALUES (2,?,?,?,?)",
                     (f"n{i}", "Анна 8 клас", f"2026-11-{day:02d}T13:00:00Z", f"2026-11-{day:02d}T14:00:00Z"))
    for i, day in enumerate((1, 8, 15, 22)):
        conn.execute("INSERT INTO events(user_id, event_id, title, start_utc, end_utc) VALUES (2,?,?,?,?)",
                     (f"d{i}", "Анна 8 клас", f"2026-12-{day:02d}T13:00:00Z", f"2026-12-{day:02d}T14:00:00Z"))
    monkeypatch.setattr(jobs, "kyiv_now", lambda: datetime(2026, 12, 10, 12, 0, tzinfo=KYIV))
    client.post("/api/mark", json={"event_id": "n1", "status": "done", "topic": "Дроби"})
    client.post("/api/mark", json={"event_id": "n2", "status": "cancelled", "cancelled_by": "tutor"})
    page = client.get("/students/child/1").text
    upcoming = page.split("Найближчі уроки")[1].split("Історія уроків")[0]
    assert "15.12" in upcoming and "22.12" in upcoming and "08.12" not in upcoming
    history = page.split("Історія уроків")[1]
    # e1 (3 Nov, from the fixture) + 6 own past lessons = 7: five shown, two behind «Показати ще»
    assert "Показати ще 2" in history and history.index("08.12.2026") < history.index("10.11.2026")
    assert "Грудень 2026" in history and "Листопад 2026" in history
    nov = client.get("/students/child/1?p=2026-11").text.split("Історія уроків")[1]
    assert "08.12.2026" not in nov and "10.11.2026" in nov
    assert "проведено 1 (1 год)" in nov and "скасовано 1" in nov and "не позначено" in nov
    assert "За цей місяць уроків немає." in client.get("/students/child/1?p=2025-01").text


def test_day_header_shows_hours_then_lessons(client):
    # 4 Nov: Дарина та Влада, 1.5 h; 3 Nov: Анна, 1 h — cancelled lessons are not counted, only mentioned
    assert re.search(r"1,5 год, 1 ур\.</span>", client.get("/?d=2026-11-04").text)
    client.post("/api/mark", json={"event_id": "e1", "status": "cancelled", "cancelled_by": "tutor"})
    assert re.search(r"0 год, 0 ур\. · 1 скас\.</span>", client.get("/?d=2026-11-03").text)


def test_today_block_lists_the_whole_day(client, tmp_path, monkeypatch):
    # phones see today at the top on any week or month: every lesson of the day, the next one with its prep open
    from datetime import datetime
    from tutorledger import jobs
    from tutorledger.config import KYIV
    conn = connect(tmp_path / "tutorledger.sqlite3")
    title = conn.execute("SELECT title FROM events WHERE event_id='e3'").fetchone()[0]   # 5 Nov, 17:00 Kyiv
    for eid, start, end in (("t1", "08:00", "09:00"), ("t2", "17:00", "18:00")):     # 5 Nov, 10:00 and 19:00
        conn.execute("INSERT INTO events(user_id, event_id, title, start_utc, end_utc) VALUES (2,?,?,?,?)",
                     (eid, title, f"2026-11-05T{start}:00Z", f"2026-11-05T{end}:00Z"))
    conn.close()
    client.post("/api/mark", json={"event_id": "e3", "status": "done", "topic": "Дроби"})
    monkeypatch.setattr(jobs, "kyiv_now", lambda: datetime(2026, 11, 5, 18, 30, tzinfo=KYIV))
    page = client.get("/?view=month&d=2026-01-01").text          # another month: today is not in the list below
    block = page.split('<section class="first"')[1].split("</section>")[0]
    assert "3 ур., 4,5 год" in block
    pos = [block.index(f'data-id="{e}"') for e in ("t1", "e3", "t2")]
    assert pos == sorted(pos)
    assert block.count('class="prep" open') == 1 and pos[2] < block.index('class="prep" open')
    assert "Минулого разу, 05.11" in block
    monkeypatch.setattr(jobs, "kyiv_now", lambda: datetime(2026, 11, 6, 9, 0, tzinfo=KYIV))
    assert "Сьогодні уроків немає." in client.get("/").text


def test_today_block_is_not_hidden_on_wide_screens():
    # the day list is one column at any width: hiding the block above 760 px left tablets without it (2026-12-05)
    from pathlib import Path
    import tutorledger
    css = (Path(tutorledger.__file__).parent / "static" / "app.css").read_text()
    assert not re.search(r"\.first\s*\{[^}]*display:\s*none", css)


def test_subjects_admin_and_lesson_subject(client):
    from tutorledger.db import connect as _connect
    login_as(client, 1)                                   # admin
    for name in ("Математика", "Фізика", "математика"):   # the third is the same subject
        client.post("/admin", data={"action": "subject_add", "name": name, "back": "/admin/subjects"})
    page = client.get("/admin/subjects").text
    assert page.count('name="subject_id"') == 4           # 2 subjects × (rename + delete)
    assert "Вчителі без предмета" in page and "Людмила" in page
    conn = _connect(client.app.state.wal_keeper.execute("PRAGMA database_list").fetchone()[2])
    sid = {r["name"]: r["id"] for r in conn.execute("SELECT * FROM subjects")}
    client.post("/admin", data={"action": "teacher_subjects", "user_id": 2, "subjects": [sid["Математика"], sid["Фізика"]],
                                "main_subject": sid["Фізика"], "back": "/admin/teacher/2"})
    assert [r["subject_id"] for r in conn.execute("SELECT * FROM teacher_subjects WHERE user_id=2 ORDER BY position")] \
        == [sid["Фізика"], sid["Математика"]]
    assert "1</b> вчитель: Людмила" in client.get("/admin/subjects").text
    login_as(client, 2)
    # main subject by default; the title can have another; one lesson can differ
    week = client.get("/?d=2026-11-03").text
    assert '"subject_name": "Фізика"' in week and 'class="chip subj">Фізика' in week
    assert 'name="subject"' in week                       # the teacher has two subjects — the form asks
    title_id = conn.execute("SELECT id FROM titles WHERE title='Анна 8 клас'").fetchone()[0]
    assert client.post(f"/api/title/{title_id}", json={"subject": str(sid["Математика"])}).status_code == 200
    assert 'class="chip subj">Математика' in client.get("/?d=2026-11-03").text
    assert client.post("/api/mark", json={"event_id": "e1", "status": "done", "subject": str(sid["Фізика"])}).status_code == 200
    client.post("/api/mark", json={"event_id": "e1", "status": "done"})     # a quick mark keeps the lesson's subject
    assert '"subject": ' + str(sid["Фізика"]) in client.get("/?d=2026-11-03").text
    assert "Фізика" in client.get("/students/child/1").text
    assert client.post("/api/mark", json={"event_id": "e1", "status": "done", "subject": "999"}).status_code == 400
    # deleting a subject: lessons fall back, nothing breaks
    login_as(client, 1)
    client.post("/admin", data={"action": "subject_delete", "subject_id": sid["Фізика"], "back": "/admin/subjects"})
    login_as(client, 2)
    week = client.get("/?d=2026-11-03").text
    assert "Фізика" not in week and 'name="subject"' not in week   # one subject left — no choice shown
    assert client.post("/admin", data={"action": "subject_add", "name": "Хімія"}).status_code == 403


def test_teacher_with_one_subject_sees_no_subject_controls(client):
    week = client.get("/?d=2026-11-03").text
    assert 'name="subject"' not in week and "chip subj" not in week
    assert 'data-field="subject"' not in client.get("/students/titles").text


def test_contacts_in_profile_schedule_and_admin_grid(client, tmp_path):
    conn = connect(tmp_path / "tutorledger.sqlite3")
    ids = {r["name"]: r["id"] for r in conn.execute("SELECT id, name FROM children")}
    anna, daryna = ids["Анна 8 клас"], ids["Дарина"]
    r = client.post(f"/api/child/{anna}", json={"contacts": [
        {"who": "Мама", "name": "Олена", "phone": "050 000 00 02", "viber": "050 000 00 02", "evil": "x"},
        {"who": "Учень", "telegram": "@anna_demo", "other": "javascript:alert(1)"},
        {"who": "Тато"}]})                                       # nothing but «who» — dropped
    assert r.status_code == 200
    saved = json.loads(conn.execute("SELECT contacts FROM children WHERE id=?", (anna,)).fetchone()[0])
    assert [c["who"] for c in saved] == ["Мама", "Учень"] and "evil" not in saved[0]
    page = client.get(f"/students/child/{anna}").text
    assert 'href="tel:+380500000002"' in page and 'href="viber://chat?number=%2B380500000002"' in page
    assert 'href="https://t.me/anna_demo"' in page and 'href="javascript' not in page
    assert "Інше посилання: javascript:alert(1)" in page            # kept as text, never as a link
    assert page.index("Учень") < page.index("Мама · Олена")       # the child's own contact first
    assert 'data-ct="telegram" value="@anna_demo"' in page and 'id="contact-new"' in page
    assert "Контакти не вказано" in client.get(f"/students/child/{daryna}").text
    # schedule: the card has the button, the contacts are on the page once
    week = client.get("/?d=2026-11-03").text
    assert f'data-contact="{anna}"' in week and week.count(f'id="ct-{anna}"') == 1
    assert f'id="ct-{daryna}"' not in week and 'id="contact-sheet"' in week
    # admin grid: an icon next to the child's name
    client.post("/api/mark", json={"event_id": "e1", "status": "done"})
    login_as(client, 1)
    grid = client.get("/admin/load?uid=2&y=2026&m=11").text
    assert f'data-contact="{anna}"' in grid and grid.count(f'id="ct-{anna}"') == 1


def test_csv_exports_neutralise_formulas(client, tmp_path):
    """CSV formula injection: a name that starts like a formula reaches Excel as text, not as a formula."""
    import csv
    import io
    conn = connect(tmp_path / "tutorledger.sqlite3")
    conn.execute("UPDATE users SET name=? WHERE id=2", ('=HYPERLINK("http://example.test","x")',))
    conn.execute("UPDATE children SET full_name='=1+1' WHERE name='Анна 8 клас'")
    read = lambda text: list(csv.reader(io.StringIO(text.lstrip("﻿")), delimiter=";"))
    names = [r[0] for r in read(client.get("/month/export?y=2026&m=11").text)[1:]]
    assert "'=1+1" in names and not any(n.startswith("=") for n in names)
    login_as(client, 1)
    cells = [c for row in read(client.get("/admin/payroll.csv?y=2026&m=11").text) for c in row]
    assert "'=HYPERLINK(\"http://example.test\",\"x\")" in cells
    assert not any(c.startswith(("=", "+", "@")) for c in cells)


def test_contact_book_reads_only_the_owners_children(client, tmp_path):
    from tutorledger.app import _contact_book
    conn = connect(tmp_path / "tutorledger.sqlite3")
    anna = conn.execute("SELECT id, user_id FROM children WHERE name='Анна 8 клас'").fetchone()
    assert anna["user_id"] != 1
    client.post(f"/api/child/{anna['id']}", json={"contacts": [{"who": "Мама", "phone": "050 000 00 02"}]})
    assert anna["id"] in _contact_book(conn, anna["user_id"], [anna["id"]])
    assert _contact_book(conn, 1, [anna["id"]]) == {}          # another user's id: the child is not theirs


INLINE_HANDLER = re.compile(r"<[a-zA-Z][^<>]*\son[a-z]+\s*=")


def _scripts_carry_the_nonce(r) -> str:
    """The page's CSP allows scripts only from our files or with its nonce — every <script> has that nonce,
    and no tag has an inline handler (onclick=…), which no nonce can allow."""
    assert r.status_code == 200, r.url
    m = re.search(r"script-src 'self' 'nonce-([\w-]+)'", r.headers["content-security-policy"])
    assert m, r.headers["content-security-policy"]
    scripts = re.findall(r"<script\b[^>]*>", r.text)
    assert scripts and all(f'nonce="{m.group(1)}"' in s for s in scripts), (r.url, scripts)
    assert not INLINE_HANDLER.search(r.text), (r.url, INLINE_HANDLER.search(r.text).group(0))
    return m.group(1)


def test_csp_allows_only_nonce_scripts_on_every_page(client, tmp_path):
    conn = connect(tmp_path / "tutorledger.sqlite3")
    anna = conn.execute("SELECT id FROM children WHERE name='Анна 8 клас'").fetchone()["id"]
    for path in ("/?d=2026-11-03", "/students", f"/students/child/{anna}", "/month?y=2026&m=11", "/settings",
                 "/sessions", "/sheet", "/students/match", "/offline", "/privacy", "/login"):
        _scripts_carry_the_nonce(client.get(path))
    first = _scripts_carry_the_nonce(client.get("/students/titles"))
    assert first != _scripts_carry_the_nonce(client.get("/students/titles"))         # a new nonce for every response
    login_as(client, 1)
    # a name with quotes used to land inside onsubmit="confirm('…')" and could break out of the JS string
    client.post("/admin", data={"action": "subject_add", "name": "x');alert(1);('"})
    for path in ("/admin?y=2026&m=11", "/admin/load?uid=2&y=2026&m=11", "/admin/teacher/2", "/admin/students",
                 "/admin/subjects", "/admin/access", "/admin/log", "/?d=2026-11-03"):
        _scripts_carry_the_nonce(client.get(path))
    page = client.get("/admin/subjects").text
    assert 'data-confirm="Видалити предмет «x&#39;);alert(1);(&#39;»' in page and "onsubmit" not in page


def test_templates_have_no_inline_handlers_and_nonce_every_script():
    """Also covers pages that are hard to reach in a test (the «server busy» page)."""
    from pathlib import Path
    import tutorledger
    for f in sorted((Path(tutorledger.__file__).parent / "templates").glob("*.html")):
        text = f.read_text(encoding="utf-8")
        assert not INLINE_HANDLER.search(text), (f.name, INLINE_HANDLER.search(text).group(0))
        for tag in re.findall(r"<script\b[^>]*>", text):
            assert 'nonce="{{ csp_nonce }}"' in tag, (f.name, tag)


def test_messages_cannot_come_from_a_link(client):
    """«?msg=…» / «?error=…» used to be shown as is: a link could put its own words on our page (phishing).
    Messages now travel once in the session; the sign-in page shows only its own error codes."""
    fake = "Акаунт заблоковано, пишіть @fake_support"
    for path in ("/settings", "/sessions", "/students/match", "/sheet"):
        assert fake not in client.get(path, params={"msg": fake}).text, path
    assert fake not in client.get("/setup", params={"error": fake}).text
    anon = TestClient(client.app)
    assert fake not in anon.get("/login", params={"error": fake}).text
    assert "(state)" in anon.get("/login?error=state").text
    r = client.post("/sessions/end", data={"id": "others"}, follow_redirects=False)
    assert r.headers["location"] == "/sessions"
    banner = '<div class="banner info">Інших сеансів немає</div>'
    assert banner in client.get("/sessions").text
    assert banner not in client.get("/sessions").text      # shown once


def test_bad_or_huge_requests_are_refused_not_crashed(client, tmp_path):
    anon = TestClient(client.app)
    assert anon.post("/api/mark", content=b"{broken", headers={"Content-Type": "application/json"}).status_code == 401
    for body in (b"{broken", b"[]", b"null", b"7", b'{"event_id": ["x"]}', b'{"event_id": "e2", "status": "done", "absent": [null]}'):
        r = client.post("/api/mark", content=body, headers={"Content-Type": "application/json"})
        assert r.status_code in (400, 404), (body, r.status_code)
    for path in ("/api/child/1", "/api/title/1"):
        assert client.post(path, content=b"[]", headers={"Content-Type": "application/json"}).status_code == 400
    assert client.post("/api/child/1", json={"merge_into": "abc"}).status_code == 400
    assert client.get("/students/child/99999999999999999999999").status_code == 404
    assert client.get("/month/export?y=2026&m=13").status_code == 400
    # nobody reads a body over the limit: a declared size gets 413 at once, a chunked one is cut off
    big = b'{"goals": "' + b"a" * 1_100_000 + b'"}'
    assert anon.post("/api/mark", content=big, headers={"Content-Type": "application/json"}).status_code == 413

    def chunks():
        for _ in range(20):
            yield b"a" * 65536
    assert client.post("/api/child/1", content=chunks(), headers={"Content-Type": "application/json"}).status_code == 413
    assert client.post("/api/child/1", json={"goals": "Дроби"}).status_code == 200


def test_merging_into_another_teachers_child_is_not_found(client, tmp_path):
    conn = connect(tmp_path / "tutorledger.sqlite3")
    conn.execute("INSERT INTO children(id, user_id, name) VALUES (900, 1, 'Чужа дитина')")
    mine = conn.execute("SELECT id FROM children WHERE user_id=2 LIMIT 1").fetchone()["id"]
    r = client.post(f"/api/child/{mine}", json={"merge_into": 900})
    assert r.status_code == 404
    assert conn.execute("SELECT COUNT(*) FROM children WHERE id IN (?, 900)", (mine,)).fetchone()[0] == 2


def test_a_huge_title_does_not_slow_parsing():
    import time
    from tutorledger.titles import parse_title
    t = time.perf_counter()
    for s in ("(" * 50000, "x (" * 30000, "а, " * 20000):
        parse_title(s)
    assert time.perf_counter() - t < 0.5
    assert [m.name for m in parse_title("Давід, Поліна та Богдан (1,5 год)")] == ["Давід", "Поліна", "Богдан"]


def test_pages_carry_the_night_off_window(client):
    assert "data-night" not in client.get("/").text
    client.app.state.settings.night_off = "01:00-07:00"
    assert '<body data-night="01:00-07:00">' in client.get("/").text   # app.js words the "no answer" banner


def test_sheet_update_remembers_whether_to_write_planned_lessons(client):
    conn = connect(client.app.state.settings.db_path)
    conn.execute("UPDATE users SET sheet_id='sheet1' WHERE id=2")   # no Google here: the run logs a problem
    page = client.get("/sheet").text
    assert 'name="planned" value="1" checked' in page                     # on by default, as before
    client.post("/sheet/update", data={"month": "2026-11"})               # the box unticked
    assert conn.execute("SELECT sheet_planned FROM users WHERE id=2").fetchone()[0] == 0
    page = client.get("/sheet").text
    assert 'name="planned" value="1" >' in page and "в таблицю не пишуться" in page
    assert "Без запланованих уроків" in page                              # the update log says how it was run
    client.post("/sheet/update", data={"month": "2026-11", "planned": "1"})
    assert conn.execute("SELECT sheet_planned FROM users WHERE id=2").fetchone()[0] == 1


def test_tabs_and_the_more_menu(client):
    import re

    def tabs(page):
        return re.findall(r'class="tab-t">([^<]+)<', page)

    login_as(client, 2)                                         # a teacher
    page = client.get("/").text
    assert tabs(page) == ["Розклад", "Учні", "Оплата", "Ще"]
    assert 'id="more-menu"' in page and 'href="/sheet"' in page and 'href="/sessions"' in page
    assert 'href="/settings" data-dialog="more-menu"' in page   # without JS the tab still leads somewhere
    assert re.search(r'<a href="/settings" data-dialog="more-menu" class="on"', client.get("/sheet").text)
    assert "Адміністрування" not in client.get("/settings").text
    assert 'href="/privacy"' not in page                       # linked from the login page only
    assert 'href="/" class="back"' in client.get("/privacy").text
    login_as(client, 1)                                         # the admin gets its own tab
    page = client.get("/admin").text
    assert tabs(page) == ["Розклад", "Учні", "Оплата", "Адмін", "Ще"]
    assert re.search(r'<a href="/admin" class="on"', page)


def test_admin_pages_use_the_whole_width_on_computers(client):
    login_as(client, 1)
    page = client.get("/admin?y=2026&m=11").text
    assert '<main class="wide">' in page and page.count('class="kpis"') == 1
    assert page.count('<div class="admin-cols') == 2          # attention | teachers, heatmap | trend
    assert page.index("Потребує уваги") < page.index("Вчителі") < page.index("Коли зайнятий центр") < page.index("Інше")
    for path in ("/admin/students", "/admin/subjects", "/admin/access", "/admin/log", "/admin/teacher/2"):
        assert '<main class="wide">' in client.get(path).text, path   # the admin tabs stay in place between pages
