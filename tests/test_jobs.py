from datetime import datetime

from tutorledger.config import KYIV
from tutorledger.jobs import auto_run_due


def kyiv(y, m, d, h, mi=0):
    return datetime(y, m, d, h, mi, tzinfo=KYIV)


def test_auto_run_only_on_report_days_after_22():
    assert auto_run_due(kyiv(2026, 11, 15, 22, 5), None)
    assert auto_run_due(kyiv(2026, 11, 30, 23, 59), "2026-11-15")
    assert auto_run_due(kyiv(2026, 2, 28, 22), None)          # останній день лютого
    assert not auto_run_due(kyiv(2026, 11, 15, 21, 59), None)  # ще рано
    assert not auto_run_due(kyiv(2026, 11, 16, 22), None)      # не звітний день
    assert not auto_run_due(kyiv(2028, 2, 28, 22), None)       # високосний: останній — 29-те


def test_auto_run_once_per_day():
    assert not auto_run_due(kyiv(2026, 11, 15, 22, 30), "2026-11-15")
