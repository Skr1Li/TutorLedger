"""School-wide students: one id per child across teachers, shared profile, admin merge."""
import json
import re

from fastapi.testclient import TestClient

from test_app import client, login_as  # noqa: F401  (fixture)
from tutorledger import school
from tutorledger.db import connect


def db(client):
    return connect(client.app.state.wal_keeper.execute("PRAGMA database_list").fetchone()[2])


def add_teacher(conn, email="t2@example.com", name="Олег"):
    conn.execute("INSERT INTO allowlist(email) VALUES (?)", (email,))
    return conn.execute("INSERT INTO users(email, name) VALUES (?,?)", (email, name)).lastrowid


def test_same_full_name_at_two_teachers_is_one_student(client):
    conn = db(client)
    client.post("/api/child/1", json={"full_name": "Демченко Анна Петрівна",
                                      "contacts": [{"who": "Мама", "phone": "050 000 00 00"}]})
    t2 = add_teacher(conn)
    other = conn.execute("INSERT INTO children(user_id, name) VALUES (?, 'Аня')", (t2,)).lastrowid
    school.update_child(conn, other, {"full_name": "демченко  анна петрівна"})
    a, b = (conn.execute("SELECT * FROM children WHERE id=?", (i,)).fetchone() for i in (1, other))
    assert a["student_id"] and a["student_id"] == b["student_id"]
    assert json.loads(b["contacts"])[0]["phone"] == "050 000 00 00"   # the shared profile reaches the other copy
    # grade changed by one teacher — the other sees it too
    school.update_child(conn, other, {"grade": "9"})
    assert conn.execute("SELECT grade FROM children WHERE id=1").fetchone()[0] == "9"


def test_new_full_name_relinks_instead_of_renaming_a_shared_student(client):
    conn = db(client)
    client.post("/api/child/1", json={"full_name": "Демченко Анна Петрівна", "grade": "8", "school": "Ліцей № 1",
                                      "contacts": [{"who": "Мама", "phone": "050 000 00 01"}]})
    t2 = add_teacher(conn)
    other = conn.execute("INSERT INTO children(user_id, name) VALUES (?, 'Аня')", (t2,)).lastrowid
    school.update_child(conn, other, {"full_name": "Демченко Анна Петрівна"})
    sid = conn.execute("SELECT student_id FROM children WHERE id=1").fetchone()[0]
    # the second teacher's guess was wrong: their Аня is another girl
    school.update_child(conn, other, {"full_name": "Коваль Анна Іванівна"})
    assert conn.execute("SELECT full_name FROM students WHERE id=?", (sid,)).fetchone()[0] == "Демченко Анна Петрівна"
    new_sid = conn.execute("SELECT student_id FROM children WHERE id=?", (other,)).fetchone()[0]
    assert new_sid != sid
    # …and she does not keep the other girl's grade, school or mother's phone (nor does her new student record)
    for table, key in (("children", other), ("students", new_sid)):
        row = conn.execute(f"SELECT grade, school, contacts FROM {table} WHERE id=?", (key,)).fetchone()
        assert tuple(row) == ("", "", "[]"), (table, tuple(row))
    assert "0500000001" in conn.execute("SELECT contacts FROM students WHERE id=?", (sid,)).fetchone()[0].replace(" ", "") \
        or "050 000 00 01" in conn.execute("SELECT contacts FROM students WHERE id=?", (sid,)).fetchone()[0]
    # a student only one teacher has is simply renamed (a typo fixed)
    client.post("/api/child/1", json={"full_name": "Демченко Ганна Петрівна"})
    assert conn.execute("SELECT full_name FROM students WHERE id=?", (sid,)).fetchone()[0] == "Демченко Ганна Петрівна"


def test_teacher_adds_another_teachers_student_and_a_new_one(client):
    conn = db(client)
    t2 = add_teacher(conn)
    kid = conn.execute("INSERT INTO children(user_id, name) VALUES (?, 'Марко')", (t2,)).lastrowid
    school.update_child(conn, kid, {"full_name": "Бондар Марко Ігорович", "grade": "7"})
    sid = conn.execute("SELECT student_id FROM children WHERE id=?", (kid,)).fetchone()[0]
    page = client.get("/students/titles").text
    data = json.loads(re.search(r'id="children-data">(.*?)</script>', page).group(1))
    marko = next(d for d in data if d["v"] == f"s:{sid}")
    assert marko["who"] == "Олег" and marko["grade"] == "7"   # name, class and who teaches — visible to everyone
    title = conn.execute("SELECT id FROM titles WHERE title='Анна 8 клас'").fetchone()[0]
    assert client.post(f"/api/title/{title}", json={"add_member": f"s:{sid}"}).status_code == 200
    mine = conn.execute("SELECT * FROM children WHERE user_id=2 AND student_id=?", (sid,)).fetchone()
    assert mine["full_name"] == "Бондар Марко Ігорович"
    page = client.get(f"/students/child/{mine['id']}").text
    assert f"ID: {sid}" in page and "також навчається" in page and "Олег" in page
    # a brand-new child typed by the teacher becomes a school student at once
    client.post(f"/api/title/{title}", json={"add_member": "Тарас"})
    taras = conn.execute("SELECT student_id FROM children WHERE user_id=2 AND name='Тарас'").fetchone()[0]
    assert taras and conn.execute("SELECT created_by FROM students WHERE id=?", (taras,)).fetchone()[0] == 2
    assert client.post(f"/api/title/{title}", json={"add_member": "s:999"}).status_code == 404


def test_admin_merges_duplicates_from_two_teachers(client):
    conn = db(client)
    client.post("/api/child/1", json={"full_name": "Демченко Анна Петрівна", "grade": "8"})
    t2 = add_teacher(conn)
    other = conn.execute("INSERT INTO children(user_id, name) VALUES (?, 'Аня Д.')", (t2,)).lastrowid
    school.update_child(conn, other, {"full_name": "Демченко Анна",
                                      "contacts": json.dumps([{"who": "Тато", "phone": "067 111 11 11"}])})
    client.post("/api/child/1", json={"contacts": [{"who": "Мама", "phone": "050 000 00 00"},
                                                   {"who": "Тато", "phone": "+380 67 111 1111"}]})
    keep = conn.execute("SELECT student_id FROM children WHERE id=1").fetchone()[0]
    drop = conn.execute("SELECT student_id FROM children WHERE id=?", (other,)).fetchone()[0]
    assert keep != drop
    login_as(client, 2)
    assert client.get("/admin/students").status_code == 403    # teachers cannot merge
    login_as(client, 1)
    page = client.get("/admin/students").text
    assert "Схоже на одну дитину" in page                     # same surname and first name
    # the search comes first, the pairs are folded under it with their count
    assert page.index('class="student-search"') < page.index("Схоже на одну дитину") and "· 1 пара" in page
    r = client.post("/admin", data={"action": "student_merge", "keep_id": keep, "drop_id": drop, "back": "/admin/students"},
                    follow_redirects=False)
    assert r.status_code == 303
    assert {r["student_id"] for r in conn.execute("SELECT student_id FROM children WHERE id IN (1, ?)", (other,))} == {keep}
    # contacts of both records are joined; the same number written differently is one contact
    kept = json.loads(conn.execute("SELECT contacts FROM children WHERE id=?", (other,)).fetchone()[0])
    assert [c["who"] for c in kept] == ["Мама", "Тато"]
    assert conn.execute("SELECT merged_into FROM students WHERE id=?", (drop,)).fetchone()[0] == keep
    assert "Схоже на одну дитину" not in client.get("/admin/students").text
    assert school.resolve(conn, drop) == keep                   # old id still leads to the kept student


def test_merge_joins_one_teachers_two_children(client):
    conn = db(client)
    s1 = school.link(conn, 3, create=True)        # Влада
    s2 = school.link(conn, 2, create=True)        # Дарина — say the admin knows they are the same child
    school.merge(conn, s1, s2)
    left = conn.execute("SELECT id FROM children WHERE user_id=2 AND student_id=?", (s1,)).fetchall()
    assert len(left) == 1                          # one teacher, one child for the student
    members = conn.execute("SELECT COUNT(*) FROM title_members WHERE child_id=?", (left[0][0],)).fetchone()[0]
    assert members == 1


def test_existing_children_with_full_names_become_students_on_upgrade(tmp_path):
    from tutorledger.db import init_db
    path = tmp_path / "old.sqlite3"
    init_db(path)
    conn = connect(path)
    conn.execute("INSERT INTO users(email) VALUES ('a@example.com'), ('b@example.com')")
    conn.execute("INSERT INTO children(user_id, name, full_name) VALUES (1, 'Аня', 'Коваль Анна'), "
                 "(2, 'Анна К.', 'коваль анна'), (1, '6 клас', '')")
    # an old database: no students yet, no link column
    conn.execute("ALTER TABLE children DROP COLUMN student_id")
    conn.execute("DELETE FROM students")
    conn.close()
    init_db(path)
    conn = connect(path)
    rows = conn.execute("SELECT name, student_id FROM children ORDER BY id").fetchall()
    assert rows[0]["student_id"] == rows[1]["student_id"] is not None and rows[2]["student_id"] is None
    assert conn.execute("SELECT COUNT(*) FROM students").fetchone()[0] == 1
