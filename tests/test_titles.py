from tutorledger.titles import Member, is_trial, normalize, parse_title


def test_individual():
    assert parse_title("Анна 8 клас") == [Member("Анна 8 клас")]


def test_pair_and_group():
    assert [m.name for m in parse_title("Дарина та Влада")] == ["Дарина", "Влада"]
    assert [m.name for m in parse_title("Давід, Поліна та Богдан")] == ["Давід", "Поліна", "Богдан"]
    assert [m.name for m in parse_title("Олег і Марко")] == ["Олег", "Марко"]


def test_hours_in_brackets_with_comma():
    assert parse_title("Ірина (1,5 год)") == [Member("Ірина", 1.5)]
    assert parse_title("Ірина (1,5 год), Олег") == [Member("Ірина", 1.5), Member("Олег")]
    assert parse_title("Ірина (2 год) та Олег (1 год)") == [Member("Ірина", 2.0), Member("Олег", 1.0)]


def test_names_with_letters_inside_words_not_split():
    # «і» inside a word is not a separator
    assert [m.name for m in parse_title("Віталій 9 клас")] == ["Віталій 9 клас"]


def test_trial():
    assert is_trial("Пробне: Максим")
    assert parse_title("Пробне: Максим") == [Member("Максим")]
    assert not is_trial("Максим")


def test_normalize():
    assert normalize("  Анна   8 КЛАС ") == "анна 8 клас"
    assert normalize("Мар’яна") == normalize("Мар'яна")


def test_extract_links():
    from tutorledger.calendar_sync import extract_links
    ev = {"hangoutLink": "https://meet.google.com/abc-defg-hij",
          "description": 'Дошка: <a href="https://miro.com/app/board/uXjVO123=/">https://miro.com/app/board/uXjVO123=/</a>'}
    assert extract_links(ev) == ("https://meet.google.com/abc-defg-hij", "https://miro.com/app/board/uXjVO123=/", "")
    ev = {"location": "https://us02web.zoom.us/j/123456?pwd=x", "description": ""}
    assert extract_links(ev)[0] == "https://us02web.zoom.us/j/123456?pwd=x"
    assert extract_links({"location": "Кабінет 3"}) == ("", "", "Кабінет 3")


def test_format_and_grade_markers():
    from tutorledger.titles import format_from, grade_from
    assert parse_title("Макар(онлайн)") == [Member("Макар")]
    assert parse_title("Поліна (онлайн)") == [Member("Поліна")]
    assert format_from("Макар(онлайн)") == "online" and format_from("Анна 8 клас") == ""
    assert grade_from("Аня Демченко 11 клас") == "11" and grade_from("Кіра 11") == "" and grade_from("4 клас Денис") == "4"


def test_lowercase_parts_are_notes_not_children():
    assert [m.name for m in parse_title("Пані Марія, день народження")] == ["Пані Марія"]
    assert [m.name for m in parse_title("Олег, перенос")] == ["Олег"]
    assert [m.name for m in parse_title("Давід, Поліна та Богдан")] == ["Давід", "Поліна", "Богдан"]
