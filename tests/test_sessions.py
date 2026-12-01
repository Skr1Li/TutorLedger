import json
from base64 import b64encode
from datetime import date, datetime

from fastapi.testclient import TestClient
from itsdangerous import TimestampSigner

from test_app import SECRET, client  # noqa: F401  (fixture)
from tutorledger import sessions
from tutorledger.config import KYIV
from tutorledger.db import connect

IPHONE = ("Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) AppleWebKit/605.1.15 "
          "(KHTML, like Gecko) Version/18.1 Mobile/15E148 Safari/604.1")
MAC_SAFARI = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 "
              "(KHTML, like Gecko) Version/18.1 Safari/605.1.15")
WIN_CHROME = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
WIN_EDGE = WIN_CHROME + " Edg/131.0.0.0"
ANDROID = ("Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 "
           "(KHTML, like Gecko) Chrome/131.0.0.0 Mobile Safari/537.36")
MAC_FIREFOX = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10.15; rv:133.0) Gecko/20100101 Firefox/133.0"


def cookie(payload: dict) -> str:
    return TimestampSigner(SECRET).sign(b64encode(json.dumps(payload).encode())).decode()


def open_db(tmp_path):
    return connect(tmp_path / "tutorledger.sqlite3")


def other_device(client, conn, uid: int, ua: str) -> tuple[TestClient, int]:
    token = sessions.start(conn, uid, ua)
    sid = conn.execute("SELECT id FROM sessions WHERE token_hash=?", (sessions._hash(token),)).fetchone()[0]
    c2 = TestClient(client.app, headers={"User-Agent": ua})
    c2.cookies.set("tl_session", cookie({"uid": uid, "sid": token}))
    return c2, sid


def test_describe_user_agents():
    assert sessions.describe(IPHONE) == ("phone", "iPhone", "Safari")
    assert sessions.describe(MAC_SAFARI) == ("computer", "Mac", "Safari")
    assert sessions.describe(WIN_CHROME) == ("computer", "Windows", "Chrome")
    assert sessions.describe(WIN_EDGE) == ("computer", "Windows", "Edge")
    assert sessions.describe(ANDROID) == ("phone", "Android", "Chrome")
    assert sessions.describe(MAC_FIREFOX) == ("computer", "Mac", "Firefox")
    assert sessions.describe("")[1] == "Невідомий пристрій"


def test_when_like_telegram():
    today = date(2026, 11, 30)   # Monday
    assert sessions.when(datetime(2026, 11, 30, 10, 0, tzinfo=KYIV), today) == "10:00"
    assert sessions.when(datetime(2026, 11, 29, 23, 0, tzinfo=KYIV), today) == "вчора"
    assert sessions.when(datetime(2026, 11, 27, 9, 0, tzinfo=KYIV), today) == "пт"
    assert sessions.when(datetime(2026, 11, 2, 9, 0, tzinfo=KYIV), today) == "02.11"
    assert sessions.when(datetime(2025, 12, 31, 9, 0, tzinfo=KYIV), today) == "31.12.2025"


def test_old_cookie_gets_a_session_and_page_lists_it(client, tmp_path):
    assert client.get("/settings").status_code == 200          # a cookie without sid — the person is not signed out
    conn = open_db(tmp_path)
    assert conn.execute("SELECT COUNT(*) FROM sessions WHERE user_id=2").fetchone()[0] == 1
    page = client.get("/sessions").text
    assert "у мережі" in page and "Інших сеансів немає" in page
    assert conn.execute("SELECT COUNT(*) FROM sessions WHERE user_id=2").fetchone()[0] == 1   # no new sessions piling up


def test_end_other_device(client, tmp_path):
    client.get("/")
    conn = open_db(tmp_path)
    phone, phone_id = other_device(client, conn, 2, IPHONE)
    assert phone.get("/?d=2026-11-03").status_code == 200
    page = client.get("/sessions").text
    assert "iPhone" in page and "Завершити всі інші сеанси" in page
    r = client.post("/sessions/end", data={"id": str(phone_id)}, follow_redirects=False)
    assert r.status_code == 303
    r = phone.get("/", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login"   # an ended session leads to the sign-in page
    assert phone.post("/api/mark", json={"event_id": "e1", "status": "done"}).status_code == 401
    assert client.get("/").status_code == 200                            # your own device keeps working


def test_end_all_others_keeps_current(client, tmp_path):
    client.get("/")
    conn = open_db(tmp_path)
    a, _ = other_device(client, conn, 2, IPHONE)
    b, _ = other_device(client, conn, 2, WIN_CHROME)
    boss, boss_id = other_device(client, conn, 1, MAC_SAFARI)
    client.post("/sessions/end", data={"id": "others"})
    assert conn.execute("SELECT COUNT(*) FROM sessions WHERE user_id=2").fetchone()[0] == 1
    assert a.get("/", follow_redirects=False).status_code == 303
    assert b.get("/", follow_redirects=False).status_code == 303
    assert client.get("/").status_code == 200
    # other people's sessions are not touched, even if their id is passed in
    client.post("/sessions/end", data={"id": str(boss_id)})
    assert boss.get("/admin").status_code == 200


def test_cannot_end_current_from_list(client, tmp_path):
    client.get("/")
    conn = open_db(tmp_path)
    sid = conn.execute("SELECT id FROM sessions WHERE user_id=2").fetchone()[0]
    r = client.post("/sessions/end", data={"id": str(sid)})
    assert "натисніть «Вийти»" in r.text
    assert client.get("/").status_code == 200


def test_logout_kills_the_cookie_for_good(client, tmp_path):
    client.get("/")
    old = next(c.value for c in client.cookies.jar if c.name == "tl_session" and c.domain)   # the cookie with the session
    client.post("/logout")
    conn = open_db(tmp_path)
    assert conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0] == 0
    thief = TestClient(client.app)
    thief.cookies.set("tl_session", old)
    r = thief.get("/", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login"   # an old cookie no longer works after «Вийти»


def test_settings_links_to_devices(client):
    page = client.get("/settings").text
    assert "Ви увійшли на 1 пристрої" in page and 'href="/sessions"' in page


def test_month_copy_hint_until_lessons_are_marked(client):
    page = client.get("/month?y=2026&m=11").text
    assert "Копіюються лише проведені уроки" in page and "data-copy-child" not in page
    assert client.post("/api/mark", json={"event_id": "e1", "status": "done"}).status_code == 200
    page = client.get("/month?y=2026&m=11").text
    assert "data-copy-child" in page and 'id="copy-month"' in page


def test_visit_extends_login_by_60_days(client, tmp_path):
    client.get("/")
    conn = open_db(tmp_path)
    r = client.get("/")
    assert "set-cookie" not in r.headers                  # no frequent writes: the server runs from a flash drive
    conn.execute("UPDATE sessions SET last_seen=datetime('now', '-1 hour')")
    r = client.get("/")
    assert "Max-Age=5184000" in r.headers.get("set-cookie", "")   # the cookie is good for 60 days from this visit again
    seen = conn.execute("SELECT last_seen >= datetime('now', '-1 minute') FROM sessions").fetchone()[0]
    assert seen == 1


TELEGRAM_IOS = ("Mozilla/5.0 (iPhone; CPU iPhone OS 18_7 like Mac OS X) AppleWebKit/605.1.15 "
                "(KHTML, like Gecko) Version/27.2.1 Mobile/24B156 Safari/604.1")


def google_login(client, monkeypatch, session: dict, ua: str = IPHONE, ipad: bool = False):
    from tutorledger import google
    monkeypatch.setattr(google, "exchange_code", lambda *a, **k: {"access_token": "x", "scope": " ".join(google.SCOPES)})
    monkeypatch.setattr(google, "userinfo", lambda token: {"email": "t@example.com", "email_verified": True, "name": "Л"})
    c = TestClient(client.app, headers={"User-Agent": ua})
    c.cookies.set("tl_session", cookie({**session, "oauth_state": "st"}))
    if ipad:
        c.cookies.set("tl_ipad", "1")
    r = c.get("/auth/callback?code=c&state=st", follow_redirects=False)
    assert r.status_code == 303, r.text
    return c


def test_sign_in_that_never_reached_the_browser_is_dropped(client, tmp_path, monkeypatch):
    conn = open_db(tmp_path)
    google_login(client, monkeypatch, {})       # the answer got lost: the browser never comes back with the cookie
    first = conn.execute("SELECT id, used FROM sessions").fetchone()
    assert first["used"] == 0
    conn.execute("UPDATE sessions SET created_at=datetime('now', '-2 hours'), last_seen=datetime('now', '-2 hours')")
    c = google_login(client, monkeypatch, {})   # the second attempt works
    assert c.get("/").status_code == 200
    rows = conn.execute("SELECT used, created_at >= datetime('now', '-1 minute') AS fresh FROM sessions").fetchall()
    assert [(r["used"], r["fresh"]) for r in rows] == [(1, 1)]   # only the new one; the lost one is gone


def test_signing_in_again_replaces_this_browsers_session(client, tmp_path, monkeypatch):
    conn = open_db(tmp_path)
    token = sessions.start(conn, 2, IPHONE)                         # this browser is signed in already
    google_login(client, monkeypatch, {"uid": 2, "sid": token})   # and taps «Увійти» again
    assert conn.execute("SELECT COUNT(*) FROM sessions WHERE user_id=2").fetchone()[0] == 1


def test_ipad_is_not_shown_as_a_mac(client, tmp_path, monkeypatch):
    c = google_login(client, monkeypatch, {}, ua=MAC_SAFARI, ipad=True)
    assert "iPad" in c.get("/sessions").text
    assert sessions.describe(sessions.with_device_hint(MAC_SAFARI, None))[1] == "Mac"
    assert sessions.describe(sessions.with_device_hint(IPHONE, "1"))[1] == "iPhone"


def test_in_app_browser_hint_on_login():
    assert sessions.in_app_browser(TELEGRAM_IOS)
    assert not sessions.in_app_browser(IPHONE) and not sessions.in_app_browser(MAC_SAFARI)
    assert not sessions.in_app_browser(ANDROID) and sessions.in_app_browser(ANDROID.replace("Pixel 8)", "Pixel 8; wv)"))


def test_login_page_shows_in_app_hint(client):
    anon = TestClient(client.app, headers={"User-Agent": TELEGRAM_IOS})
    page = anon.get("/login").text
    assert 'id="inapp-note">' in page
    anon = TestClient(client.app, headers={"User-Agent": IPHONE})
    assert 'id="inapp-note" hidden>' in anon.get("/login").text
