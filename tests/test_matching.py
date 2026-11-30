from tutorledger.matching import RosterEntry, suggest

# Made-up full names, structured like real ones
ROSTER = [
    RosterEntry("Демченко Анна Петрівна", "11"),
    RosterEntry("Мороз Анна Ігорівна", "8"),
    RosterEntry("Білоус Поліна Сергіївна", "11"),
    RosterEntry("Остапчук Поліна Олегівна", "7"),
    RosterEntry("Левченко Давид Сергійович", "11"),
    RosterEntry("Гаврилюк Ірина Володимирівна", "11"),
    RosterEntry("Яковенко Анастасія Ігорівна БО", "11"),
    RosterEntry("Руденко Марія Андріївна", "9"),
    RosterEntry("Тимошенко Кіра Михайлівна", "11"),
]


def pick(name, grade=""):
    s = suggest(name, grade, ROSTER)
    return s.entry.pib if s.entry and s.confident else None


def test_surname_and_diminutive():
    assert pick("Аня Демченко 11 клас") == "Демченко Анна Петрівна"
    assert pick("Остапчук Поліна") == "Остапчук Поліна Олегівна"
    assert pick("Руденко Марія") == "Руденко Марія Андріївна"


def test_first_name_with_grade_disambiguates():
    assert pick("Аня 8 клас") == "Мороз Анна Ігорівна"
    assert pick("Анна 11 клас") == "Демченко Анна Петрівна"
    assert pick("Кіра 11 клас") == "Тимошенко Кіра Михайлівна"


def test_unique_first_name_and_spelling_variants():
    assert pick("Ірина") == "Гаврилюк Ірина Володимирівна"
    assert pick("Іра") == "Гаврилюк Ірина Володимирівна"
    assert pick("Давід") == "Левченко Давид Сергійович"     # і/и
    assert pick("Настя") == "Яковенко Анастасія Ігорівна БО"


def test_ambiguous_or_unknown_is_not_confident():
    assert pick("Поліна") is None          # two Полінас, no grade
    assert pick("Аня") is None             # two Аннас
    assert pick("Денис 4 клас") is None    # not in the sheet
    s = suggest("Поліна", "", ROSTER)
    assert {e.pib for e in s.candidates} == {"Білоус Поліна Сергіївна", "Остапчук Поліна Олегівна"}


def test_long_event_titles_are_never_auto_matched():
    roster = ROSTER + [RosterEntry("Марченко Олександр Іванович", "11")]
    s = suggest("Основи програмування (Лаб) 101/ Корпус I Петренко Олег Іванович", "", roster)
    assert not s.confident
    assert suggest("Олександр", "", roster).confident


def test_grade_mismatch_is_only_a_hint():
    roster = [RosterEntry("Гордієнко Мілана Євгенівна", "10")]
    s = suggest("Мілана 11 клас", "", roster)
    assert s.entry and s.entry.pib.startswith("Гордієнко") and not s.confident
