"""Lessons without the calendar, handing lessons and children over (lessons.py)."""
from datetime import date

from test_app import client, login_as  # noqa: F401  (the fixture)
from test_sheets import ev
from tutorledger.calendar_sync import sync_calendar
from tutorledger.db import connect
from tutorledger.fake_google import FakeSheets


def db(client):
    return connect(client.app.state.wal_keeper.execute("PRAGMA database_list").fetchone()[2])


def events(conn, uid):
    return {r["event_id"]: r for r in conn.execute("SELECT * FROM events WHERE user_id=?", (uid,))}


def resync(conn, uid, items):
    g = FakeSheets()
    g.event_list = items
    sync_calendar(conn, conn.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone(), g, date(2026, 11, 28))


# fictional lessons of their own; the first sync replaces the fixture calendar (e1..e3 go away)
CAL = [ev("f1", "Учень А 8 клас", 3, 15), ev("f2", "Учень Б та Учень В", 4, 16, 90), ev("f3", "Учень Г (1,5 год)", 5, 17)]


def start(client):
    conn = db(client)
    resync(conn, 2, CAL)
    return conn


def test_teacher_adds_weekly_lesson_with_a_new_child_and_deletes_the_rest(client):
    conn = start(client)
    kid = conn.execute("SELECT id FROM children WHERE user_id=2 AND name='Учень Г'").fetchone()["id"]
    r = client.post("/lessons/add", data={"date": "2026-11-09", "time": "18:30", "minutes": "90", "child": [str(kid)],
                                          "new": "Учень Д 7 клас", "weekly": "1", "until": "2026-11-30"},
                    follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/?d=2026-11-09"
    mine = [e for e in events(conn, 2).values() if e["source"] == "manual"]
    assert len(mine) == 4 and {e["title"] for e in mine} == {"Учень Г та Учень Д 7 клас"}
    assert sorted(e["start_utc"] for e in mine)[0] == "2026-11-09T16:30:00Z" and len({e["series"] for e in mine}) == 1
    page = client.get("/?d=2026-11-09").text
    assert "без календаря" in page and "Додано 4 уроки" in page and 'id="add-lesson"' in page
    assert 'data-minutes="45"' in page and 'data-minutes="90"' in page                 # quick lengths
    assert conn.execute("SELECT grade FROM children WHERE user_id=2 AND name='Учень Д 7 клас'").fetchone()["grade"] == "7"
    # a calendar sync does not take lessons added by hand for deleted calendar events
    resync(conn, 2, CAL)
    assert all(e["removed"] == 0 for e in events(conn, 2).values() if e["source"] == "manual")
    first, second, *_ = sorted(mine, key=lambda e: e["start_utc"])
    client.post("/api/mark", json={"event_id": first["event_id"], "status": "done"})
    r = client.post("/lessons/delete", data={"event_id": first["event_id"], "next": "/"})
    assert "уже позначено" in r.text
    client.post("/lessons/delete", data={"event_id": second["event_id"], "following": "1", "next": "/"})
    left = [e for e in events(conn, 2).values() if e["source"] == "manual" and not e["removed"]]
    assert [e["event_id"] for e in left] == [first["event_id"]]
    # a calendar lesson cannot be deleted here
    client.post("/lessons/delete", data={"event_id": "f1", "next": "/"})
    assert events(conn, 2)["f1"]["removed"] == 0


def test_bad_lesson_form_says_what_is_wrong(client):
    r = client.post("/lessons/add", data={"date": "2026-11-09", "time": "18:30"}, follow_redirects=False)
    assert r.headers["location"] == "/?add=1"
    assert "хоча б одну дитину" in client.get("/").text
    # a year typed with two digits: the lesson would be saved in the year 26 and never seen again
    r = client.post("/lessons/add", data={"date": "0026-11-09", "time": "18:30", "new": "Учень Е"})
    assert "Вкажіть дату й час" in r.text
    r = client.post("/lessons/add", data={"date": "2026-11-09", "time": "18:30", "new": "Учень Е та Учень Є"})
    assert "не підходить" in r.text


def test_admin_adds_a_lesson_in_any_teachers_journal(client):
    login_as(client, 1)
    client.post("/admin/view", data={"user_id": "2", "next": "/?add=1"})
    page = client.get("/").text
    assert 'action="/admin/view"' in page and "Журнал вчителя" in page
    client.post("/lessons/add", data={"date": "2026-11-10", "time": "10:00", "new": "Остап"})
    conn = db(client)
    e = [e for e in events(conn, 2).values() if e["source"] == "manual"][0]
    assert e["title"] == "Остап" and e["created_by"] == "boss@example.com"


def test_new_student_without_calendar(client):
    r = client.post("/students/new", data={"name": "Соломія", "grade": "6"}, follow_redirects=False)
    conn = db(client)
    cid = conn.execute("SELECT id, grade FROM children WHERE user_id=2 AND name='Соломія'").fetchone()
    assert r.headers["location"] == f"/students/child/{cid['id']}" and cid["grade"] == "6"
    assert "«+ Урок»" in client.get(f"/students/child/{cid['id']}").text
    assert "Соломія" in client.get("/students").text
    client.post("/students/new", data={"name": "Соломія"})
    assert conn.execute("SELECT COUNT(*) FROM children WHERE user_id=2 AND name='Соломія'").fetchone()[0] == 1


def test_admin_hands_a_lesson_over_and_back(client):
    conn = start(client)
    assert client.post("/lessons/move", data={"event_id": "f1", "to_user": "1"}).status_code == 403   # teachers cannot
    login_as(client, 1)
    client.post("/admin/view", data={"user_id": "2", "next": "/"})
    client.post("/lessons/move", data={"event_id": "f1", "to_user": "1", "next": "/?d=2026-11-03"})
    assert events(conn, 2)["f1"]["removed"] == 2
    copy = events(conn, 1)["mv:2:f1"]
    assert copy["source"] == "moved" and copy["title"] == "Учень А 8 клас"
    # the calendar moves the lesson: the copy follows, the original stays hidden
    moved = [ev("f1", "Учень А 8 клас", 3, 17), *CAL[1:]]
    resync(conn, 2, moved)
    assert events(conn, 2)["f1"]["removed"] == 2 and events(conn, 1)["mv:2:f1"]["start_utc"] == events(conn, 2)["f1"]["start_utc"]
    client.post("/admin/view", data={"user_id": "1", "next": "/"})
    page = client.get("/?d=2026-11-03").text
    assert "заміна · від Людмила" in page
    # the admin's journal pays for it now
    client.post("/api/mark", json={"event_id": "mv:2:f1", "status": "done"})
    assert conn.execute("SELECT status FROM marks WHERE user_id=1 AND event_id='mv:2:f1'").fetchone()["status"] == "done"
    r = client.post("/lessons/return", data={"event_id": "mv:2:f1"})
    assert "уже позначено" in r.text                            # a marked lesson stays where it was given
    client.post("/api/mark", json={"event_id": "mv:2:f1", "status": ""})
    client.post("/lessons/return", data={"event_id": "mv:2:f1"})
    assert "mv:2:f1" not in events(conn, 1) and events(conn, 2)["f1"]["removed"] == 0
    # the calendar removes a handed-over lesson: its copy goes too
    client.post("/admin/view", data={"user_id": "2", "next": "/"})
    client.post("/lessons/move", data={"event_id": "f1", "to_user": "1"})
    resync(conn, 2, CAL[1:])
    assert events(conn, 2)["f1"]["removed"] == 1 and events(conn, 1)["mv:2:f1"]["removed"] == 1


def test_admin_hands_a_child_over_from_a_date(client):
    conn = start(client)
    kid = conn.execute("SELECT id FROM children WHERE user_id=2 AND name='Учень Г'").fetchone()["id"]
    client.post("/api/child/%d" % kid, json={"full_name": "Тестенко Учень Гамма"})
    login_as(client, 1)
    client.post("/admin/view", data={"user_id": "2", "next": "/"})
    page = client.get(f"/students/child/{kid}").text
    assert "Передати іншому вчителю" in page
    page = client.post(f"/students/child/{kid}/transfer", data={"to_user": "1", "since": "2026-11-01"}).text
    assert "Передано уроків: 1" in page and "Зупинити передачу" in page
    assert events(conn, 2)["f3"]["removed"] == 2 and "mv:2:f3" in events(conn, 1)
    # the new teacher's child is the same school student
    sid = conn.execute("SELECT student_id FROM children WHERE id=?", (kid,)).fetchone()["student_id"]
    new = conn.execute("SELECT * FROM children WHERE user_id=1 AND student_id=?", (sid,)).fetchone()
    assert new is not None and new["full_name"] == "Тестенко Учень Гамма"
    # a lesson the calendar adds later goes over by itself
    resync(conn, 2, [*CAL, ev("f9", "Учень Г (1,5 год)", 12, 17)])
    assert events(conn, 2)["f9"]["removed"] == 2 and "mv:2:f9" in events(conn, 1)
    client.post(f"/students/child/{kid}/transfer/cancel")
    resync(conn, 2, [*CAL, ev("f9", "Учень Г (1,5 год)", 12, 17), ev("f10", "Учень Г (1,5 год)", 19, 17)])
    assert events(conn, 2)["f10"]["removed"] == 0
    # teachers cannot hand children over
    login_as(client, 2)
    assert client.post(f"/students/child/{kid}/transfer", data={"to_user": "1"}).status_code == 403


def test_hidden_lessons_cannot_be_marked_and_a_child_can_be_handed_back(client):
    conn = start(client)
    kid = conn.execute("SELECT id FROM children WHERE user_id=2 AND name='Учень Г'").fetchone()["id"]
    login_as(client, 1)
    client.post("/admin/view", data={"user_id": "2", "next": "/"})
    client.post(f"/students/child/{kid}/transfer", data={"to_user": "1", "since": "2026-11-01"})
    assert events(conn, 2)["f3"]["removed"] == 2
    # a page opened before the hand-over (or a phone's offline queue) cannot mark the hidden original
    r = client.post("/api/mark", json={"event_id": "f3", "status": "done"})
    assert r.status_code == 409 and "передано" in r.json()["error"]
    client.post("/lessons/delete", data={"event_id": "f2", "next": "/"})     # (a calendar lesson: not deleted)
    resync(conn, 2, [CAL[0], CAL[2]])                                        # f2 left the calendar
    assert client.post("/api/mark", json={"event_id": "f2", "status": "done"}).status_code == 409
    # giving one lesson back while the child is handed over would bounce at the next sync: refused with a reason
    client.post("/admin/view", data={"user_id": "1", "next": "/"})
    r = client.post("/lessons/return", data={"event_id": "mv:2:f3"})
    assert "зупиніть передачу" in r.text and "mv:2:f3" in events(conn, 1)
    # handing the child back stops the first transfer and brings its lessons back
    new = conn.execute("SELECT id FROM children WHERE user_id=1 AND name='Учень Г'").fetchone()["id"]
    r = client.post(f"/students/child/{new}/transfer", data={"to_user": "2", "since": "2026-11-01"})
    assert "Передано уроків: 1" in r.text
    assert events(conn, 2)["f3"]["removed"] == 0 and "mv:2:f3" not in events(conn, 1)
    assert conn.execute("SELECT COUNT(*) FROM transfers WHERE from_user=2").fetchone()[0] == 0
    resync(conn, 2, [CAL[0], CAL[2]])
    assert events(conn, 2)["f3"]["removed"] == 0                              # stays with its teacher


def test_free_windows_between_lessons_of_a_day():
    from datetime import datetime
    from types import SimpleNamespace as L
    from tutorledger.ledger import free_windows

    def at(day, h, m=0):
        return datetime(2026, 11, day, h, m)

    def lesson(eid, day, h1, m1, h2, m2, status=None):
        return L(event_id=eid, day=date(2026, 11, day), start=at(day, h1, m1), end=at(day, h2, m2), status=status)

    got = free_windows([
        lesson("a", 10, 12, 0, 13, 0),
        lesson("c", 10, 15, 40, 16, 40),              # 10 minutes after b: a break, not a window
        lesson("b", 10, 14, 30, 15, 30),              # out of order on purpose
        lesson("x", 10, 17, 0, 18, 0, "cancelled"),   # a cancelled lesson frees its time
        lesson("d", 10, 18, 0, 19, 0),
        lesson("e", 10, 18, 30, 19, 15),              # overlaps d: no window
        lesson("f", 11, 9, 0, 10, 0),                 # next day: no window from the evening before
    ])
    assert got == {"b": (at(10, 13), at(10, 14, 30)), "d": (at(10, 16, 40), at(10, 18))}


def test_schedule_shows_a_window_between_lessons(client):
    conn = db(client)
    resync(conn, 2, [ev("w1", "Учень А", 10, 12), ev("w2", "Учень Б", 10, 14), ev("w3", "Учень В", 10, 15, 90)])
    page = client.get("/?d=2026-11-10").text
    assert page.count('class="gap"') == 1 and "Вікно 1 год" in page and "13:00–14:00" in page
    assert 'class="days compact"' in page                     # the week is short rows too
    assert page.count('overdue expanded') == 3                # past unmarked lessons open from the start
    assert '<span class="who">Учень А</span>' in page and '<span class="tags"></span>' in page   # no chips: one line
    assert 'id="days-hint"' in page and "колір учня чи групи" in page
    assert 'id="mark-more"' in page and "Більше: нотатка, формат, пробний<" in page


def _slot(eid, day, start, end, *kids, status=None):
    """A lesson for the pure day rules: times as "9:30", kids as ids."""
    from datetime import datetime
    from types import SimpleNamespace as L

    def at(text):
        h, m = text.split(":")
        return datetime(2026, 11, day, int(h), int(m))
    return L(event_id=eid, day=date(2026, 11, day), start=at(start), end=at(end), status=status,
             members=[L(child_id=k) for k in kids])


def test_overlaps_between_lessons_of_a_day():
    from tutorledger.ledger import overlaps
    got = overlaps([
        _slot("a", 10, "9:00", "10:00", 1),
        _slot("b", 10, "9:30", "11:00", 2),                       # starts before a ends
        _slot("c", 10, "11:00", "12:00", 1),                      # back to back with b: fine
        _slot("long", 10, "13:00", "16:00", 1),
        _slot("inside", 10, "13:15", "13:45", 2),
        _slot("later", 10, "15:00", "17:00", 3),                  # "inside" is over by now, the long one is not
        _slot("x", 10, "16:30", "17:30", 4, status="cancelled"),  # a cancelled lesson takes no time
        _slot("dot", 10, "13:30", "13:30", 5),                    # an event of zero length neither
        _slot("next", 11, "9:00", "10:00", 1),
    ])
    assert {k: f"{o.start:%H:%M}-{o.end:%H:%M}" for k, o in got.items()} == {
        "b": "09:30-10:00", "inside": "13:15-13:45", "later": "15:00-16:00"}
    assert not any(o.same_child for o in got.values())


def test_an_overlap_with_the_same_child_looks_like_a_duplicate():
    from tutorledger.ledger import overlaps
    got = overlaps([
        _slot("one", 10, "9:00", "10:00", 1),
        _slot("copy", 10, "9:00", "10:00", 1),
        _slot("solo", 10, "12:00", "13:00", 1),
        _slot("group", 10, "12:30", "13:30", 2, 1),               # the same child alone and in a group
        _slot("long", 10, "15:00", "18:00", 1),
        _slot("early", 10, "15:00", "15:30", 2),
        _slot("late", 10, "17:00", "18:00", 2),                   # child 2 was here before, but not at the same time
    ])
    assert {k: o.same_child for k, o in got.items()} == {"copy": True, "group": True, "early": False, "late": False}


def test_schedule_shows_a_strip_where_lessons_overlap(client, monkeypatch):
    import re
    from datetime import datetime
    from tutorledger import jobs
    from tutorledger.ledger import KYIV
    conn = db(client)
    monkeypatch.setattr(jobs, "kyiv_now", lambda: datetime(2026, 11, 10, 8, 0, tzinfo=KYIV))
    resync(conn, 2, [ev("o1", "Учень А", 10, 12, 90), ev("o2", "Учень Б", 10, 13), ev("o3", "Учень В", 10, 16),
                     ev("o4", "Учень В", 10, 16)])

    def order(page):
        return [a or b for a, b in re.findall(r'<article [^>]*data-id="(o\d)"|<div class="(gap[^"]*)"', page)]

    page = client.get("/?d=2026-11-10").text
    # today is on the page twice: the block on top and the week below
    assert order(page) == ["o1", "gap clash", "o2", "gap", "o3", "gap clash", "o4"] * 2
    first, second = re.findall(r'<div class="gap clash".*?</div>', page, re.S)[:2]
    assert "Накладка 30 хв" in first and "13:00–13:30" in first
    assert "Схоже на дубль" in second and "16:00–17:00" in second
    # once one of the two is cancelled there is nothing to warn about
    for eid in ("o2", "o4"):
        assert client.post("/api/mark", json={"event_id": eid, "status": "cancelled", "cancelled_by": "tutor"}).status_code == 200
    assert "gap clash" not in order(client.get("/?d=2026-11-10").text)


def test_students_page_lists_children_with_their_next_lesson(client, monkeypatch):
    import re
    from datetime import datetime
    from tutorledger import jobs
    from tutorledger.ledger import KYIV
    conn = start(client)
    monkeypatch.setattr(jobs, "kyiv_now", lambda: datetime(2026, 11, 4, 10, 0, tzinfo=KYIV))
    kid = {r["name"]: r["id"] for r in conn.execute("SELECT id, name FROM children WHERE user_id=2")}
    client.post("/api/mark", json={"event_id": "f1", "status": "done"})
    client.post(f"/api/child/{kid['Учень А 8 клас']}", json={"full_name": "Тестова Учениця Андріївна"})
    client.post(f"/api/child/{kid['Учень Г']}", json={"status": "trial"})
    client.post(f"/api/child/{kid['Учень Б']}", json={"contacts": [{"who": "Мама", "phone": "050 000 00 02"}]})

    def rows(page):
        return re.findall(r'<a class="kid-main" href="/students/child/(\d+)"', page)

    page = client.get("/students").text
    mine = {str(i) for n, i in kid.items() if n.startswith("Учень")}
    listed = rows(page)                     # the fixture's own children are still there (their names stay unhidden)
    assert mine <= set(listed) and len(listed) == len(set(listed))
    assert f"Усі {len(listed)}" in page and "Пробні 1" in page and f"Без ПІБ {len(listed) - 1}" in page
    assert "останній урок 03.11" in page                                   # Учень А: done yesterday, nothing ahead
    assert page.count("Далі: сьогодні, 16:00") == 2                         # the group: Б and В, each on its own row
    assert "Далі: завтра, 17:00" in page                                   # Учень Г
    assert f'data-contact="{kid["Учень Б"]}"' in page                       # «Зв'язатися» only where there are contacts
    assert 'data-filter=".kid"' in page and 'href="/students/titles"' in page
    assert 'data-key="учень а 8 клас тестова учениця андріївна"' in page   # the search looks at the ПІБ too
    assert rows(client.get("/students?f=trial").text) == [str(kid["Учень Г"])]
    assert str(kid["Учень А 8 клас"]) not in rows(client.get("/students?f=nofio").text)
    titles = client.get("/students/titles").text                            # the calendar names and ПІБ moved here
    assert 'class="card title-card' in titles and 'data-cfield="full_name"' in titles


def test_students_archive_delete_hide_and_restore(client, monkeypatch):
    import json
    import re
    from datetime import datetime
    from tutorledger import jobs
    from tutorledger.ledger import KYIV
    conn = start(client)
    monkeypatch.setattr(jobs, "kyiv_now", lambda: datetime(2026, 11, 4, 10, 0, tzinfo=KYIV))
    kid = {r["name"]: r["id"] for r in conn.execute("SELECT id, name FROM children WHERE user_id=2")}
    a, g = kid["Учень А 8 клас"], kid["Учень Г"]
    client.post("/api/mark", json={"event_id": "f1", "status": "done"})

    def rows(page):
        return re.findall(r'<li class="kid[^"]*" data-kid data-id="(\d+)"', page)

    page = client.get("/students").text
    assert {str(a), str(g)} <= set(rows(page))
    assert f'data-id="{a}" data-name="Учень А 8 клас" data-conducted="1" data-upcoming="0"' in page
    assert f'data-id="{g}" data-name="Учень Г" data-conducted="0" data-upcoming="1"' in page
    assert 'id="kid-merge"' in page and 'id="kid-confirm"' in page and 'id="kid-menu"' in page
    picker = json.loads(re.search(r'id="kids-data">(.*?)</script>', page).group(1))
    assert {k["id"] for k in picker} >= {a, g}
    # «не учень» is refused for a child with a conducted lesson — it would change the pay
    r = client.post(f"/api/child/{a}", json={"archive": "hidden"})
    assert r.status_code == 409 and "проведен" in r.json()["error"]
    # «Видалити»: off the list, into the archive; the lesson stays in the schedule and in the pay
    assert client.post(f"/api/child/{a}", json={"archive": "deleted"}).status_code == 200
    page = client.get("/students").text
    assert str(a) not in rows(page) and "Архів 1" in page
    assert a not in {k["id"] for k in json.loads(re.search(r'id="kids-data">(.*?)</script>', page).group(1))}
    archive = client.get("/students?f=archive").text
    assert rows(archive) == [str(a)] and "видалено" in archive and "Видалено 04.11" in archive
    assert "Учень А 8 клас" in client.get("/?d=2026-11-03").text
    # «Приховати: не учень»: the calendar name is hidden everywhere
    assert client.post(f"/api/child/{g}", json={"archive": "hidden"}).status_code == 200
    page = client.get("/?d=2026-11-05").text
    assert "«Учень Г» в архіві" in page and 'class="who">Учень Г' not in page   # the message once, the lesson gone
    archive = client.get("/students?f=archive").text
    assert set(rows(archive)) == {str(a), str(g)} and "не учень" in archive and "Архів 2" in archive
    # «Повернути» brings both back as they were
    for cid in (a, g):
        assert client.post(f"/api/child/{cid}", json={"restore": True}).status_code == 200
    assert 'class="who">Учень Г' in client.get("/?d=2026-11-05").text
    page = client.get("/students").text
    assert {str(a), str(g)} <= set(rows(page)) and "Архів 0" in page
    # the child page has the same actions, and «Повернути» when archived
    assert 'data-kid-act="merge"' in client.get(f"/students/child/{g}").text
    client.post(f"/api/child/{g}", json={"archive": "deleted"})
    assert 'data-kid-act="restore"' in client.get(f"/students/child/{g}").text


def test_add_lesson_children_fold_into_one_field(client):
    # «+ Урок»: the children are behind one field that opens a list; the form still posts `child`
    page = client.get("/?add=1").text
    form = page.split('id="add-lesson"')[1].split("</dialog>")[0]
    assert 'data-al-toggle' in form and 'aria-expanded="false"' in form and "Виберіть дітей" in form
    assert 'id="al-list" hidden' in form and 'data-al-done' in form
    assert form.count('name="child"') >= 2
    # the Ukrainian alphabet (plain code points put І before А); archived children are not offered
    import re
    names = re.findall(r'name="child" value="\d+" data-name="([^"]+)"', form)
    assert names == sorted(names, key=lambda n: "абвгґдеєжзиіїйклмнопрстуфхцчшщьюя".find(n[0].lower()))
    kid = int(re.search(r'name="child" value="(\d+)"', form).group(1))
    assert client.post(f"/api/child/{kid}", json={"archive": "deleted"}).status_code == 200
    assert f'name="child" value="{kid}"' not in client.get("/?add=1").text.split('id="add-lesson"')[1]


def _series(client, until="2026-11-30", **extra):
    """«Учень Д» on Mondays 18:30 from 9 November; returns the lessons in order."""
    client.post("/lessons/add", data={"date": "2026-11-09", "time": "18:30", "new": "Учень Д", "weekly": "1",
                                      "until": until, **extra})
    return [e["event_id"] for e in sorted(events(db(client), 2).values(), key=lambda e: e["start_utc"])
            if e["source"] == "manual"]


def times(conn, ids):
    ev_ = events(conn, 2)
    return [ev_[i]["start_utc"] for i in ids]


def test_moves_one_lesson_of_a_series(client):
    conn = start(client)
    ids = _series(client)
    r = client.post("/lessons/reschedule", data={"event_id": ids[0], "date": "2026-11-10", "time": "12:00", "minutes": "90",
                                                 "next": "/"}, follow_redirects=False)
    assert r.headers["location"] == "/?d=2026-11-10"
    assert "Урок перенесено: Вт, 10.11 о 12:00" in client.get("/?d=2026-11-10").text
    assert times(conn, ids) == ["2026-11-10T10:00:00Z", "2026-11-16T16:30:00Z", "2026-11-23T16:30:00Z", "2026-11-30T16:30:00Z"]
    assert events(conn, 2)[ids[0]]["end_utc"] == "2026-11-10T11:30:00Z"
    resync(conn, 2, CAL)                                     # the calendar sync leaves the new time alone
    assert times(conn, ids)[0] == "2026-11-10T10:00:00Z"


def test_moves_the_rest_of_a_series_but_not_marked_lessons(client):
    conn = start(client)
    ids = _series(client)
    client.post("/api/mark", json={"event_id": ids[2], "status": "done"})
    r = client.post("/lessons/reschedule", data={"event_id": ids[1], "date": "2026-11-18", "time": "19:00", "minutes": "60",
                                                 "following": "1", "next": "/"})
    assert "Перенесено 2 уроки, перший: Ср, 18.11 о 19:00" in r.text
    assert times(conn, ids) == ["2026-11-09T16:30:00Z", "2026-11-18T17:00:00Z", "2026-11-23T16:30:00Z", "2026-12-02T17:00:00Z"]


def test_moved_series_keeps_its_time_across_the_clock_change(client):
    conn = start(client)
    client.post("/lessons/add", data={"date": "2027-03-22", "time": "18:30", "new": "Учень Д", "weekly": "1", "until": "2027-03-29"})
    ids = [e["event_id"] for e in sorted(events(conn, 2).values(), key=lambda e: e["start_utc"]) if e["source"] == "manual"]
    client.post("/lessons/reschedule", data={"event_id": ids[0], "date": "2027-03-23", "time": "17:00", "minutes": "60",
                                             "following": "1"})
    assert times(conn, ids) == ["2027-03-23T15:00:00Z", "2027-03-30T14:00:00Z"]      # 17:00 in Kyiv both times


def test_only_unmarked_manual_lessons_can_be_moved(client):
    conn = start(client)
    ids = _series(client)
    form = {"date": "2026-11-12", "time": "12:00", "minutes": "60", "next": "/"}
    before = times(conn, ["f1", *ids])
    assert "у календарі" in client.post("/lessons/reschedule", data={**form, "event_id": "f1"}).text
    client.post("/api/mark", json={"event_id": ids[0], "status": "done"})
    assert "зніміть позначку" in client.post("/lessons/reschedule", data={**form, "event_id": ids[0]}).text
    assert "від 15 хвилин" in client.post("/lessons/reschedule", data={**form, "event_id": ids[1], "minutes": "5"}).text
    assert "дату й час" in client.post("/lessons/reschedule", data={**form, "event_id": ids[1], "time": "25:00"}).text
    assert "дату й час" in client.post("/lessons/reschedule", data={**form, "event_id": ids[1], "date": "0026-11-12"}).text
    assert "не знайдено" in client.post("/lessons/reschedule", data={**form, "event_id": "nope"}).text
    assert times(conn, ["f1", *ids]) == before
    login_as(client, 1)                                      # another journal: the id belongs to teacher 2
    assert "не знайдено" in client.post("/lessons/reschedule", data={**form, "event_id": ids[1]}).text
    assert times(conn, ["f1", *ids]) == before


def test_overlap_is_a_warning_not_a_refusal(client):
    conn = start(client)                                     # f1: 3 November 15:00–16:00
    ask = lambda **b: client.post("/api/lessons/clash", json={"date": "2026-11-03", "minutes": "60", **b}).json()
    assert ask(time="15:30")["one"] == "Накладка: 03.11 о 15:00 — Учень А 8 клас"
    assert ask(time="16:00")["one"] == "" and ask(time="14:00")["one"] == ""          # back to back
    assert ask(time="14:30", minutes="120")["one"] != ""                              # a longer lesson around it
    assert ask(date="2026-10-27", time="15:30", weekly=True, until="2026-11-10")["one"].startswith("Накладка: 03.11")
    assert ask(time="")["one"] == "" and ask(time="15:30", minutes="9999")["one"] == ""
    r = client.post("/lessons/add", data={"date": "2026-11-03", "time": "15:30", "new": "Учень Д"})
    assert "Урок додано. Накладка: 03.11 о 15:00" in r.text
    # a cancelled lesson takes no time
    client.post("/api/mark", json={"event_id": "f1", "status": "cancelled", "cancelled_by": "student"})
    mine = next(e["event_id"] for e in events(conn, 2).values() if e["source"] == "manual")
    assert ask(time="15:00", event_id=mine) == {"one": "", "rest": ""}                # nor does the lesson being moved


def test_overlap_of_the_later_lessons_of_a_series(client):
    conn = start(client)
    ids = _series(client, until="2026-11-16")
    client.post("/lessons/add", data={"date": "2026-11-17", "time": "12:00", "new": "Учень Е"})
    r = client.post("/api/lessons/clash", json={"event_id": ids[0], "date": "2026-11-10", "time": "12:30", "minutes": 60}).json()
    assert r == {"one": "", "rest": "Накладка: 17.11 о 12:00 — Учень Е"}
    assert client.post("/api/lessons/clash", json={"event_id": "f1", "date": "2026-11-10", "time": "12:30"}).status_code == 409
    page = client.get("/?d=2026-11-09").text
    assert 'action="/lessons/reschedule"' in page and '"day": "2026-11-09"' in page and '"minutes": 60' in page
