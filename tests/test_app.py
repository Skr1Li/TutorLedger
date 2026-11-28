import json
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
    assert r.status_code == 400  # треба вказати, хто скасував
    r = client.post("/api/mark", json={"event_id": "e1", "status": "cancelled", "cancelled_by": "tutor", "late": True})
    assert r.status_code == 200
    page = client.get("/month?y=2026&m=11").text
    assert "225" in page  # Дарина 1,5 год × 150
    csv = client.get("/month/export?y=2026&m=11").text
    assert "Дарина;03.11.2026" not in csv and "Дарина;04.11.2026;груп;1,5" in csv


def test_students_edit(client):
    r = client.post("/api/child/1", json={"full_name": "Демченко Анна Петрівна", "grade": "8"})
    assert r.status_code == 200
    assert "Демченко Анна Петрівна" in client.get("/students").text
    r = client.post("/api/title/1", json={"price": "300", "color": "#123456"})
    assert r.status_code == 200
    assert "300" in client.get("/?d=2026-11-03").text


def test_admin_view_is_readonly(client):
    client.cookies.set("tl_session", login_cookie(1))
    assert client.get("/admin").status_code == 200
    r = client.post("/admin/view", data={"user_id": "2"}, follow_redirects=False)
    assert r.status_code == 303
    assert "лише читання" in client.get("/?d=2026-11-03").text
    r = client.post("/api/mark", json={"event_id": "e1", "status": "done"})
    assert r.status_code == 403
    r = client.post("/admin", data={"action": "allow", "email": "new@gmail.com", "role": "tutor"}, follow_redirects=False)
    assert r.status_code == 303
    assert "new@gmail.com" in client.get("/admin").text


def test_foreign_origin_rejected(client):
    r = client.post("/api/mark", json={"event_id": "e1", "status": "done"}, headers={"Origin": "https://evil.example"})
    assert r.status_code == 403
