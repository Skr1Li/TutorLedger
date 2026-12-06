from datetime import datetime

from tutorledger.config import KYIV
from tutorledger.stats import log_batches


def item(hh, mm, who="Вчителька", owner="Вчителька", status="done", title="Урок", what="статус", by_admin=False, day=5):
    return {"when": datetime(2026, 12, day, hh, mm, tzinfo=KYIV), "who": who, "by_admin": by_admin, "owner": owner,
            "title": title, "start": None, "status": status, "cancelled_by": None, "late": 0, "what": what}


def test_log_batches_group_one_sitting():
    items = [                                        # newest first, as the page reads them
        item(21, 59, title="Учень 1"), item(21, 58, title="Група 2", what="тема"), item(21, 56, title="Учень 1", status="cancelled"),
        item(21, 50, who="Адмін", by_admin=True),    # someone else in between: a new card
        item(21, 40, title="Учень 3"),
        item(20, 30, title="Учень 3"),                    # more than 30 min before the previous one: another sitting
        item(21, 0, day=4),                           # another day
    ]
    b = log_batches(items)
    assert [len(x["items"]) for x in b] == [3, 1, 1, 1, 1]
    first = b[0]
    assert (first["first"].strftime("%H:%M"), first["last"].strftime("%H:%M")) == ("21:56", "21:59")
    assert first["titles"] == ["Учень 1", "Група 2"]
    assert (first["done"], first["cancelled"], first["unmarked"]) == (2, 1, 0)
    assert b[1]["by_admin"] and b[1]["who"] == "Адмін"
