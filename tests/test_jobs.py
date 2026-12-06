from datetime import datetime

from tutorledger.config import KYIV
from tutorledger.jobs import auto_run_due


def kyiv(y, m, d, h, mi=0):
    return datetime(y, m, d, h, mi, tzinfo=KYIV)


def test_auto_run_only_on_report_days_after_22():
    assert auto_run_due(kyiv(2026, 11, 15, 22, 5), None)
    assert auto_run_due(kyiv(2026, 11, 30, 23, 59), "2026-11-15")
    assert auto_run_due(kyiv(2026, 2, 28, 22), None)          # last day of February
    assert not auto_run_due(kyiv(2026, 11, 15, 21, 59), None)  # too early
    assert not auto_run_due(kyiv(2026, 11, 16, 22), None)      # not a report day
    assert not auto_run_due(kyiv(2028, 2, 28, 22), None)       # leap year: the last day is the 29th


def test_auto_run_once_per_day():
    assert not auto_run_due(kyiv(2026, 11, 15, 22, 30), "2026-11-15")


def test_backup_db_makes_a_standalone_copy_and_keeps_last_n(tmp_path):
    import sqlite3
    from datetime import date

    from tutorledger.config import Settings
    from tutorledger.db import connect, init_db
    from tutorledger.jobs import backup_db, backup_due

    settings = Settings(base_url="http://x", google_client_id="", google_client_secret="", secret_key="k",
                        data_dir=tmp_path)
    init_db(settings.db_path)
    conn = connect(settings.db_path)
    conn.execute("INSERT INTO allowlist(email) VALUES ('a@example.com')")
    conn.close()
    # right after midnight, before the server goes off for the night; a server that was off makes it on waking
    assert backup_due(settings, kyiv(2026, 11, 29, 0, 1)) and backup_due(settings, kyiv(2026, 11, 29, 7, 1))
    for d in range(1, 6):
        path = backup_db(settings, date(2026, 11, d), keep=3)
    assert sorted(p.name for p in (tmp_path / "backups").iterdir()) == [
        "tutorledger-2026-11-03.sqlite3", "tutorledger-2026-11-04.sqlite3", "tutorledger-2026-11-05.sqlite3"]
    copy = sqlite3.connect(path)
    assert copy.execute("PRAGMA journal_mode").fetchone()[0] == "delete"
    assert copy.execute("SELECT email FROM allowlist").fetchone()[0] == "a@example.com"
    assert not backup_due(settings, kyiv(2026, 11, 5, 4))


def test_night_off_window_is_read_from_the_environment(monkeypatch, tmp_path):
    from tutorledger.config import load_settings

    monkeypatch.setenv("TUTORLEDGER_ENV", str(tmp_path / "none.env"))
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("NIGHT_OFF", " 01:00 - 07:00 ")
    assert load_settings().night_off == "01:00-07:00"
    for bad in ("1:00-7:00", "25:00-07:00", "night", ""):
        monkeypatch.setenv("NIGHT_OFF", bad)
        assert load_settings().night_off == ""
