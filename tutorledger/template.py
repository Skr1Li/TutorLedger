"""A new «Облік уроків» Google Sheet in the same layout as the center's sample.

Formulas are written in English with commas: the Sheets API always takes formulas in en_US,
and a Ukrainian-locale sheet shows them with «;».
"""
from __future__ import annotations

from datetime import date

from .ledger import MONTHS, last_day
from .sheets import col_letter, date_to_serial

PLAN = (2, 3)
DAY1 = 4                      # E
SEP = (34, 35)                # AI:AJ «ЗП» between day 15 and day 16
DAY16 = 36                    # AK
TOTALS = (68, 69)             # BQ, BR
REPORTS, SCHEDULE = 70, 71    # BS «ЗВІТИ», BT «Графік»
SUM_LABEL = 72                # BU
NCOLS = 77                    # up to BY


def day_cols(day: int) -> tuple[int, int]:
    base = DAY1 + (day - 1) * 2 if day <= 15 else DAY16 + (day - 16) * 2
    return base, base + 1


def _rgb(hex_: str) -> dict:
    h = hex_.lstrip("#")
    return {"red": int(h[0:2], 16) / 255, "green": int(h[2:4], 16) / 255, "blue": int(h[4:6], 16) / 255}


def _cell(value=None, *, bg: str | None = None, bold=False, italic=False, fmt: dict | None = None, wrap=False) -> dict:
    c: dict = {}
    if isinstance(value, str) and value.startswith("="):
        c["userEnteredValue"] = {"formulaValue": value}
    elif isinstance(value, str):
        c["userEnteredValue"] = {"stringValue": value}
    elif isinstance(value, (int, float)):
        c["userEnteredValue"] = {"numberValue": value}
    f: dict = {"verticalAlignment": "MIDDLE"}
    if bg:
        f["backgroundColor"] = _rgb(bg)
    if bold or italic:
        f["textFormat"] = {"bold": bold, "italic": italic}
    if fmt:
        f["numberFormat"] = fmt
    if wrap:
        f["wrapStrategy"] = "WRAP"
    c["userEnteredFormat"] = f
    return c


def _merge(sid: int, r0: int, r1: int, c0: int, c1: int) -> dict:
    return {"sheetId": sid, "startRowIndex": r0, "endRowIndex": r1, "startColumnIndex": c0, "endColumnIndex": c1}


def month_sheet(sid: int, year: int, month: int, people: list[tuple[str, str]],
                rate_ind: float, rate_grp: float) -> dict:
    nrows_students = max(len(people), 7)          # the «ЗП» block on the right takes rows 3–9
    trial = 2 + nrows_students                    # index of the «Пробне» row
    last = trial + 1                              # number of the «Пробне» row (1-based) for formulas
    ndays = last_day(year, month)
    rows = [[{} for _ in range(NCOLS)] for _ in range(trial + 1)]

    # Row 1
    rows[0][0] = _cell(MONTHS[month - 1], bg="#F1C232", bold=True)
    rows[0][PLAN[0]] = _cell("Індив", bg="#F4CCCC")
    rows[0][PLAN[1]] = _cell("Пара/група", bg="#F4CCCC")
    for d in range(1, 32):
        ci, cg = day_cols(d)
        missing = d > ndays
        rows[0][ci] = _cell("Індив", bg="#B7B7B7" if missing else "#D9D9D9")
        rows[0][cg] = _cell("Пара/група", bg="#B7B7B7" if missing else "#FFFFFF")
        if not missing:
            rows[1][ci] = _cell(date_to_serial(date(year, month, d)), bold=True,
                                fmt={"type": "DATE", "pattern": "dd.mm, ddd"})
        else:
            rows[1][ci] = _cell(bg="#B7B7B7")
            rows[1][cg] = _cell(bg="#B7B7B7")
    rows[0][SEP[0]] = _cell("ЗП", bg="#6AA84F", bold=True)
    rows[0][TOTALS[0]] = _cell("Індив", bg="#D9D9D9")
    rows[0][TOTALS[1]] = _cell("Пара/група")
    rows[0][REPORTS] = _cell("ЗВІТИ", bold=True)
    rows[0][SCHEDULE] = _cell("Графік", bg="#CCCCCC", bold=True)
    rows[0][SUM_LABEL] = _cell("ЗП", bg="#6AA84F", bold=True)
    rows[0][73] = _cell("01-15", bg="#EFEFEF", italic=True)
    rows[0][75] = _cell("16-31", bg="#EFEFEF", italic=True)

    # Row 2
    rows[1][0] = _cell("ПІБ", bold=True)
    rows[1][1] = _cell("Клас", bold=True)
    rows[1][PLAN[0]] = _cell("план", bg="#F4CCCC")
    for c, t in zip(range(73, 77), ["Індивідуальні", "Пара/група", "Індивідуальні", "Пара/група"]):
        rows[1][c] = _cell(t)

    # Students + «Пробне»
    ind_cols_1 = [col_letter(day_cols(d)[0]) for d in range(1, 16)]
    grp_cols_1 = [col_letter(day_cols(d)[1]) for d in range(1, 16)]
    ind_cols_2 = [col_letter(day_cols(d)[0]) for d in range(16, 32)]
    grp_cols_2 = [col_letter(day_cols(d)[1]) for d in range(16, 32)]
    for i in range(nrows_students + 1):
        r = 2 + i
        if i < len(people):
            pib, grade = people[i]
            rows[r][0] = _cell(pib)
            try:
                rows[r][1] = _cell(float(grade.replace(",", "."))) if grade else _cell()
            except ValueError:
                rows[r][1] = _cell(grade)
        elif r == trial:
            rows[r][0] = _cell("Пробне", bold=True)
        for d in range(1, 32):
            ci, cg = day_cols(d)
            bg = "#B7B7B7" if d > ndays else None
            rows[r][ci] = _cell(bg=bg or "#D9D9D9")
            rows[r][cg] = _cell(bg=bg or "#FFFFFF")
        rows[r][PLAN[0]] = _cell(bg="#F4CCCC")
        rows[r][PLAN[1]] = _cell(bg="#F4CCCC")
        n = r + 1
        rows[r][TOTALS[0]] = _cell("=" + "+".join(f"{c}{n}" for c in ind_cols_1 + ind_cols_2))
        rows[r][TOTALS[1]] = _cell("=" + "+".join(f"{c}{n}" for c in grp_cols_1 + grp_cols_2))
        rows[r][REPORTS] = _cell(wrap=True)
        rows[r][SCHEDULE] = _cell(bg="#CCCCCC")

    def sums(cols: list[str]) -> str:
        return "=SUM(" + ", ".join(f"{c}3:{c}{last}" for c in cols) + ")"

    block = {
        2: ["Кількість занять", sums(ind_cols_1), sums(grp_cols_1), sums(ind_cols_2), sums(grp_cols_2)],
        3: ["Всього занять", "=SUM(BV3:BW3)", None, "=SUM(BX3:BY3)", None],
        4: ["Оплата заняття", rate_ind, rate_grp, rate_ind, rate_grp],
        5: ["Сума по уроках", "=BV3*BV5", "=BW3*BW5", "=BX3*BX5", "=BY3*BY5"],
        6: ["Сума за період", "=SUM(BV6:BW6)", None, "=SUM(BX6:BY6)", None],
        7: ["Всього:", "=BV7+BX7", None, None, None],
        8: ["Зп по запланованим", None, f"=SUM(C3:C{last})*BV5", f"=SUM(D3:D{last})*BW5", "=BW9+BX9"],
    }
    for r, vals in block.items():
        for off, v in enumerate(vals):
            bg = "#EFEFEF" if r == 8 else None
            rows[r][SUM_LABEL + off] = _cell(v, bg=bg, bold=(off == 0 and r == 7))

    merges = [
        _merge(sid, 0, 1, 0, 2),
        _merge(sid, 1, 2, PLAN[0], PLAN[1] + 1),
        _merge(sid, 0, trial + 1, SEP[0], SEP[1] + 1),
        _merge(sid, 0, 2, TOTALS[0], TOTALS[0] + 1),
        _merge(sid, 0, 2, TOTALS[1], TOTALS[1] + 1),
        _merge(sid, 0, 2, REPORTS, REPORTS + 1),
        _merge(sid, 0, 2, SCHEDULE, SCHEDULE + 1),
        _merge(sid, 0, 2, SUM_LABEL, SUM_LABEL + 1),
        _merge(sid, 0, 1, 73, 75),
        _merge(sid, 0, 1, 75, 77),
        _merge(sid, 3, 4, 73, 75),
        _merge(sid, 3, 4, 75, 77),
        _merge(sid, 8, 9, 72, 74),
    ]
    for d in range(1, ndays + 1):
        ci, cg = day_cols(d)
        merges.append(_merge(sid, 1, 2, ci, cg + 1))

    widths = [{"startIndex": 0, "endIndex": 1, "px": 230}, {"startIndex": 1, "endIndex": 2, "px": 50},
              {"startIndex": 2, "endIndex": 70, "px": 44}, {"startIndex": REPORTS, "endIndex": REPORTS + 1, "px": 320},
              {"startIndex": SCHEDULE, "endIndex": SCHEDULE + 1, "px": 200},
              {"startIndex": SUM_LABEL, "endIndex": NCOLS, "px": 110}]
    return {
        "properties": {
            "sheetId": sid, "title": MONTHS[month - 1], "index": 1,
            "gridProperties": {"rowCount": max(trial + 20, 60), "columnCount": NCOLS + 3,
                               "frozenRowCount": 2, "frozenColumnCount": 2},
        },
        "data": [{
            "startRow": 0, "startColumn": 0,
            "rowData": [{"values": r} for r in rows],
            "columnMetadata": _widths(widths),
        }],
        "merges": merges,
    }


def _widths(spec: list[dict]) -> list[dict]:
    out = [{"pixelSize": 44} for _ in range(NCOLS)]
    for s in spec:
        for i in range(s["startIndex"], s["endIndex"]):
            out[i] = {"pixelSize": s["px"]}
    return out


def students_sheet(people: list[tuple[str, str]]) -> dict:
    header = ["ПІБ", "Клас", "навчальний заклад", "ПІБ батьків", "номер телефону батьків"]
    rows = [{"values": [_cell(h, italic=True, bold=True) for h in header]}]
    for pib, grade in people:
        rows.append({"values": [_cell(pib), _cell(grade)]})
    return {
        "properties": {"sheetId": 0, "title": "Дані про учнів", "index": 0,
                       "gridProperties": {"frozenRowCount": 1}},
        "data": [{"startRow": 0, "startColumn": 0, "rowData": rows,
                  "columnMetadata": [{"pixelSize": 260}, {"pixelSize": 60}, {"pixelSize": 260},
                                     {"pixelSize": 260}, {"pixelSize": 180}]}],
    }


def spreadsheet_body(title: str, year: int, month: int, people: list[tuple[str, str]],
                     rate_ind: float, rate_grp: float) -> dict:
    return {
        "properties": {"title": title, "locale": "uk_UA", "timeZone": "Europe/Kyiv"},
        "sheets": [students_sheet(people), month_sheet(1001, year, month, people, rate_ind, rate_grp)],
    }
