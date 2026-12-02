"""Contacts of a student and the family: numbers, nicks and links → buttons."""
import json
import sqlite3

from tutorledger import contacts
from tutorledger.contacts import clean, people, person, phone, union
from tutorledger.db import init_db, connect


def hrefs(c: dict) -> dict[str, str]:
    return {a.kind: a.href for a in person(c).actions}


def test_phone_numbers():
    assert phone("050 000 00 02") == "+380500000002"            # the local way, with the trunk 0
    assert phone("+380 (50) 000-00-02") == "+380500000002"
    assert phone("380500000002") == "+380500000002"              # country code without «+»
    assert phone("0048 600 000 000") == "+48600000000"
    assert phone("+48 600 000 000") == "+48600000000"
    assert phone("50 000 00 02") == ""                           # too short to guess the country
    assert phone("@olena") == "" and phone("t.me/olena") == "" and phone("") == ""


def test_links_for_each_network():
    c = {"who": "Мама", "name": "Олена", "phone": "050 000 00 02", "viber": "050 000 00 02",
         "telegram": "@olena_p", "whatsapp": "+380 50 000 00 02", "signal": "0500000002",
         "instagram": "https://www.instagram.com/olena.p/", "facebook": "facebook.com/olena.petrenko",
         "other": "https://example.com/olena"}
    h = hrefs(c)
    assert h == {
        "phone": "tel:+380500000002",
        "viber": "viber://chat?number=%2B380500000002",
        "telegram": "https://t.me/olena_p",
        "whatsapp": "https://wa.me/380500000002",
        "signal": "https://signal.me/#p/+380500000002",
        "instagram": "https://ig.me/m/olena.p",
        "facebook": "https://m.me/olena.petrenko",
        "other": "https://example.com/olena",
    }
    assert person(c).title == "Мама · Олена"
    assert hrefs({"telegram": "0500000002"})["telegram"] == "https://t.me/+380500000002"   # Telegram by number
    assert hrefs({"telegram": "t.me/olena_p"})["telegram"] == "https://t.me/olena_p"
    assert hrefs({"instagram": "@olena.p"})["instagram"] == "https://ig.me/m/olena.p"
    assert hrefs({"facebook": "https://m.me/olena.petrenko"})["facebook"] == "https://m.me/olena.petrenko"
    assert hrefs({"whatsapp": "https://wa.me/380500000002"})["whatsapp"] == "https://wa.me/380500000002"


def test_facebook_profile_without_a_nick_opens_the_profile():
    p = person({"facebook": "https://m.facebook.com/profile.php?id=100012345"})
    assert [(a.label, a.href) for a in p.actions] == [("Facebook, профіль", "https://www.facebook.com/profile.php?id=100012345")]


def test_unsafe_or_unknown_text_never_becomes_a_link():
    p = person({"who": "Тато", "other": "javascript:alert(1)", "viber": "є в групі класу",
                "instagram": "https://evil.example/olena", "phone": "немає"})
    assert p.actions == []
    assert "Інше посилання: javascript:alert(1)" in p.notes and "Viber: є в групі класу" in p.notes
    assert "Телефон: немає" in p.notes
    for a in person({"other": "http://example.com/x?a=1#b", "telegram": "https://t.me/olena"}).actions:
        assert a.href.startswith("https://")


def test_clean_keeps_known_fields_and_drops_empty_contacts():
    raw = [{"who": "Мама", "phone": " 050  000 00 02 ", "evil": "x"}, {"who": "Тато"}, "junk",
           {"who": "Учень", "telegram": "@kid"}] + [{"phone": str(i)} for i in range(20)]
    out = clean(raw)
    assert out[0]["phone"] == "050 000 00 02" and "evil" not in out[0]
    assert all(set(c) == set(contacts.FIELDS) for c in out)
    assert len(out) == contacts.MAX_CONTACTS and out[1]["who"] == "Учень"     # «Тато» with nothing else is dropped
    assert clean("not a list") == [] and contacts.load("{broken") == []
    assert [p.title for p in people(out[:2])] == ["Учень", "Мама"]            # the child's own contact goes first


def test_union_skips_the_same_number_written_differently():
    a = [{"who": "Мама", "name": "", "phone": "050 000 00 02"}]
    b = [{"who": "Мама", "name": "Олена", "phone": "+380500000002"}, {"who": "Тато", "name": "Ігор", "phone": ""}]
    assert [c["who"] for c in union(a, b)] == ["Мама", "Тато"]


def test_old_parent_fields_become_the_first_contact(tmp_path):
    path = tmp_path / "old.sqlite3"
    old = sqlite3.connect(path)
    old.executescript("""
        CREATE TABLE users (id INTEGER PRIMARY KEY, email TEXT UNIQUE NOT NULL);
        CREATE TABLE children (id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL, name TEXT NOT NULL,
            full_name TEXT NOT NULL DEFAULT '', grade TEXT NOT NULL DEFAULT '',
            parent_name TEXT NOT NULL DEFAULT '', parent_phone TEXT NOT NULL DEFAULT '');
        INSERT INTO users(id, email) VALUES (1, 't@example.com');
        INSERT INTO children(user_id, name, full_name, parent_name, parent_phone)
            VALUES (1, 'Аня', 'Демченко Анна', 'Демченко Олена', '050 000 00 02'), (1, 'Петро', '', '', '');
    """)
    old.commit()
    old.close()
    init_db(path)
    conn = connect(path)
    rows = {r["name"]: r for r in conn.execute("SELECT * FROM children")}
    assert json.loads(rows["Аня"]["contacts"]) == [{"who": "Батьки", "name": "Демченко Олена", "phone": "050 000 00 02"}]
    assert rows["Петро"]["contacts"] == "[]"
    # the school student created from the child carries the contacts too
    s = conn.execute("SELECT contacts FROM students WHERE id=?", (rows["Аня"]["student_id"],)).fetchone()
    assert json.loads(s["contacts"])[0]["phone"] == "050 000 00 02"
