"""What the parents paid (payments.py): debts by month, oldest first; only for the admin."""
from datetime import date

from test_app import client, login_as  # noqa: F401  (client is a fixture)
from tutorledger import payments, school
from tutorledger.db import connect, init_db
from tutorledger.ledger import is_orphan, merge_children

TODAY = date(2026, 12, 10)


def start(client, tmp_path):
    """Accounting from October; child 1: one November lesson, 500 UAH for the parents, and one more in December."""
    conn = connect(tmp_path / "tutorledger.sqlite3")
    payments.set_since(conn, 2026, 10)
    client.post("/api/mark", json={"event_id": "e1", "status": "done"})
    conn.execute("INSERT INTO events(user_id, event_id, title, start_utc, end_utc, source) SELECT user_id, 'dec', title, "
                 "'2026-12-02T13:00:00Z', '2026-12-02T14:00:00Z', 'manual' FROM events WHERE event_id='e1'")
    client.post("/api/mark", json={"event_id": "dec", "status": "done"})
    return conn


def first(conn, y, m, today=TODAY):
    return next((p for p in payments.overview(conn, y, m, today).payers if 1 in p.children), None)


def test_accounting_starts_with_the_month_the_feature_first_ran(tmp_path):
    path = tmp_path / "x.sqlite3"
    init_db(path)
    conn = connect(path)
    from tutorledger.jobs import kyiv_now
    assert payments.since(conn) == (kyiv_now().year, kyiv_now().month)
    payments.set_since(conn, 2026, 10)
    init_db(path)                                     # the next start keeps what the admin chose
    assert payments.since(conn) == (2026, 10)


def test_a_payment_covers_the_oldest_month_first(client, tmp_path):
    conn = start(client, tmp_path)
    p = first(conn, 2026, 12)
    assert (p.before, p.charged, p.debt_before, p.to_pay, p.status) == (500, 500, 500, 1000, "unpaid")
    payments.add_payment(conn, 1, 700, date(2026, 12, 5), "картка", "", "x")
    p = first(conn, 2026, 12)
    assert (p.debt_before, p.covered, p.due, p.to_pay, p.status) == (0, 200, 300, 300, "partial")
    # looking back: November was paid in December
    assert first(conn, 2026, 11).status == "paid" and first(conn, 2026, 11).advance == 0
    payments.add_payment(conn, 1, 450, date(2026, 12, 6), "готівка", "", "x")
    p = first(conn, 2026, 12)
    assert (p.to_pay, p.status, p.advance) == (0, "paid", 150)
    ov = payments.overview(conn, 2026, 12, TODAY)
    assert ov.received == 1150 and payments.overview(conn, 2026, 11, TODAY).received == 0


def test_lessons_before_the_start_are_not_a_debt(client, tmp_path):
    conn = start(client, tmp_path)
    payments.set_since(conn, 2026, 12)
    p = first(conn, 2026, 12)
    assert (p.before, p.to_pay) == (0, 500)
    assert payments.debts(conn, TODAY) == []
    payments.set_since(conn, 2026, 10)
    assert [(p.child_id, p.debt_before) for p in payments.debts(conn, TODAY)] == [(1, 500)]
    # an unmarked lesson is not owed yet, only planned
    solo = next(p for p in payments.overview(conn, 2026, 11, TODAY).payers if p.planned == 750)
    assert (solo.charged, solo.to_pay, solo.status) == (0, 0, "none")


def test_one_payer_for_a_student_of_two_teachers(client, tmp_path):
    conn = start(client, tmp_path)
    s = school.link(conn, 1, create=True)
    other = conn.execute("INSERT INTO children(user_id, name, student_id) VALUES (1, 'Аня', ?)", (s,)).lastrowid
    conn.execute("INSERT INTO titles(user_id, title_key, title) VALUES (1, 'аня', 'Аня')")
    tid = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
    conn.execute("INSERT INTO title_members(title_id, child_id) VALUES (?,?)", (tid, other))
    conn.execute("INSERT INTO events(user_id, event_id, title, start_utc, end_utc, source) VALUES "
                 "(1, 'b1', 'Аня', '2026-12-03T13:00:00Z', '2026-12-03T14:00:00Z', 'manual')")
    conn.execute("INSERT INTO marks(user_id, event_id, status) VALUES (1, 'b1', 'done')")
    payments.add_payment(conn, other, 1500, date(2026, 12, 5), "картка", "", "x")
    p = first(conn, 2026, 12)
    assert set(p.children) == {1, other} and p.charged == 1000 and p.status == "paid" and len(p.teachers) == 2


def test_merging_children_keeps_their_payments(client, tmp_path):
    conn = start(client, tmp_path)
    payments.add_payment(conn, 2, 300, date(2026, 12, 5), "картка", "", "x")
    merge_children(conn, 2, 2, 1)
    assert [r["child_id"] for r in conn.execute("SELECT child_id FROM parent_payments")] == [1]


def test_a_child_with_payments_is_not_deleted_with_its_last_title(client, tmp_path):
    conn = start(client, tmp_path)
    conn.execute("DELETE FROM title_members WHERE child_id=2")
    assert is_orphan(conn, 2)
    payments.add_payment(conn, 2, 300, date(2026, 12, 5), "картка", "", "x")
    assert not is_orphan(conn, 2)


def test_reminder_names_the_sums_but_no_surname(client, tmp_path):
    conn = start(client, tmp_path)
    conn.execute("UPDATE children SET name='Остап 7 клас', full_name='Тестенко Остап' WHERE id=1")
    payments.add_payment(conn, 1, 100, date(2026, 12, 5), "картка", "", "x")
    text = payments.reminder(first(conn, 2026, 12), 2026, 12)
    assert text == ("Добрий день! Нагадуємо про оплату занять: Остап.\n"
                    "Грудень: заняття 02.12 — 1 год, 500 грн.\n"
                    "Борг за попередні місяці: 400 грн.\n"
                    "До сплати: 900 грн. Дякуємо!")


def test_payments_page_is_for_the_admin_only(client, tmp_path):
    conn = start(client, tmp_path)
    form = {"action": "parent_payment", "child_id": "1", "amount": "1 000,50", "paid_on": "2026-12-05", "method": "готівка"}
    assert client.get("/admin/payments").status_code == 403
    assert client.post("/admin", data=form).status_code == 403
    assert conn.execute("SELECT COUNT(*) FROM parent_payments").fetchone()[0] == 0
    login_as(client, 1)
    page = client.get("/admin/payments?y=2026&m=11").text
    assert 'data-pay="1"' in page and 'data-amount="500"' in page and "Нагадуємо про оплату занять: " in page
    back = "/admin/payments?y=2026&m=11"
    r = client.post("/admin", data={**form, "back": back}, follow_redirects=False)
    assert r.headers["location"] == back
    row = conn.execute("SELECT * FROM parent_payments").fetchone()
    assert (row["amount"], row["method"], row["created_by"]) == (1000.5, "готівка", "boss@example.com")
    assert "Оплату записано: 1 000,50 грн" in client.get(back).text
    assert ">Винні 0<" in client.get(back).text and "Боржників немає" in client.get(back + "&f=debt").text
    client.post("/admin", data={"action": "parent_payment_delete", "payment_id": str(row["id"]), "back": back})
    assert conn.execute("SELECT COUNT(*) FROM parent_payments").fetchone()[0] == 0
    for bad in ({"amount": "0"}, {"amount": "inf"}, {"amount": "-5"}, {"paid_on": ""}, {"paid_on": "0026-12-05"},
                {"child_id": "999"}):
        client.post("/admin", data={**form, **bad})
    assert conn.execute("SELECT COUNT(*) FROM parent_payments").fetchone()[0] == 0
    client.post("/admin", data={"action": "parents_since", "ym": "2026-11"})
    assert payments.since(conn) == (2026, 11)
    client.post("/admin", data={"action": "parents_since", "ym": "2026-13"})
    assert payments.since(conn) == (2026, 11)
