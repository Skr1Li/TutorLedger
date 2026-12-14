"""Writes the journal into the «Облік уроків» Google Sheet in the center's own layout.

Layout of a month tab (as in the sample):
  row 1: «Листопад» | … | Індив | Пара/група | Індив | Пара/група … | ЗП | … | ЗВІТИ | Графік | ЗП block
  row 2: ПІБ | Клас | план | (date of day 1) | | (date of day 2) | | …
  rows 3…: students; then the «Пробне» row.
Columns are found by their headers and rows by full name, so moved or deleted rows do not break
the sheet. Formulas, manual values, «ЗВІТИ» and «Графік» are never touched.
"""
from __future__ import annotations

import sqlite3
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

from . import rates as rates_mod
from .google import GoogleClient
from .ledger import MONTHS, Lesson, last_day
from .titles import normalize

TRIAL_KEY = "__trial__"
ROW_SEEN = "__row__"
SERIAL_EPOCH = date(1899, 12, 30)
PLANNED_COLOR = {"red": 0.29, "green": 0.53, "blue": 0.91}  # light blue
NORMAL_COLOR = {"red": 0.0, "green": 0.0, "blue": 0.0}
MISSING_DAY_BG = {"red": 0.72, "green": 0.72, "blue": 0.72}
ERRORS = ("#REF!", "#VALUE!", "#ERROR!", "#N/A", "#DIV/0!", "#NAME?", "#NUM!", "#NULL!")
TEXT_FIELDS = "userEnteredFormat.textFormat.italic,userEnteredFormat.textFormat.foregroundColorStyle"
MAX_COL = 120  # up to column DP
MAX_ROW = 400


class LayoutError(RuntimeError):
    pass


def col_letter(idx: int) -> str:
    s = ""
    idx += 1
    while idx:
        idx, rem = divmod(idx - 1, 26)
        s = chr(65 + rem) + s
    return s


def a1(row: int, col: int) -> str:
    return f"{col_letter(col)}{row + 1}"


def quote_tab(title: str) -> str:
    return "'" + title.replace("'", "''") + "'"


def serial_to_date(value: float) -> date:
    return SERIAL_EPOCH + timedelta(days=int(value))


def date_to_serial(d: date) -> int:
    return (d - SERIAL_EPOCH).days


# --- Tab model -----------------------------------------------------------------------------

@dataclass
class Cell:
    value: Any = None       # a number, a string or None
    formula: bool = False
    is_date: bool = False
    italic: bool = False
    formatted: str = ""

    @property
    def number(self) -> float | None:
        return float(self.value) if isinstance(self.value, (int, float)) and not isinstance(self.value, bool) else None

    @property
    def empty(self) -> bool:
        return self.value is None or self.value == ""


@dataclass
class Grid:
    sheet_id: int
    title: str
    cells: list[list[Cell]]

    def at(self, r: int, c: int) -> Cell:
        if r < len(self.cells) and c < len(self.cells[r]):
            return self.cells[r][c]
        return Cell()

    def text(self, r: int, c: int) -> str:
        v = self.at(r, c).value
        return str(v).strip() if v is not None else ""

    @property
    def nrows(self) -> int:
        return len(self.cells)


def parse_grid(data: dict) -> Grid:
    sheet = data["sheets"][0]
    props = sheet["properties"]
    rows: list[list[Cell]] = []
    block = (sheet.get("data") or [{}])[0]
    for rd in block.get("rowData", []) or []:
        row = []
        for v in rd.get("values", []) or []:
            ue = v.get("userEnteredValue", {}) or {}
            ev = v.get("effectiveValue", {}) or {}
            fmt = v.get("effectiveFormat", {}) or {}
            value = None
            if "numberValue" in ev:
                value = ev["numberValue"]
            elif "stringValue" in ev:
                value = ev["stringValue"]
            elif "boolValue" in ev:
                value = ev["boolValue"]
            row.append(Cell(
                value=value,
                formula="formulaValue" in ue,
                is_date=(fmt.get("numberFormat", {}) or {}).get("type") in ("DATE", "DATE_TIME"),
                italic=bool((fmt.get("textFormat", {}) or {}).get("italic")),
                formatted=v.get("formattedValue", ""),
            ))
        rows.append(row)
    return Grid(sheet_id=props["sheetId"], title=props["title"], cells=rows)


@dataclass
class Layout:
    plan: tuple[int, int] | None
    days: list[tuple[int, int]]           # 31 pairs (individual, group), by position
    totals: tuple[int, int] | None
    first_row: int
    trial_row: int | None
    rows: dict[int, str]                    # row index → normalised full name
    copy_segments: list[tuple[int, int]]    # columns copied into a new row
    dates: dict[int, date] = field(default_factory=dict)  # day number → date from row 2

    def day_cols(self, day: int) -> tuple[int, int]:
        return self.days[day - 1]

    def find_row(self, key: str) -> int | None:
        for r, k in self.rows.items():
            if k == key:
                return r
        for r, k in self.rows.items():  # «Яковенко Анастасія Ігорівна БО»
            if k.startswith(key + " "):
                return r
        return None


def detect_layout(grid: Grid) -> Layout:
    pairs: list[tuple[int, int]] = []
    width = max((len(r) for r in grid.cells[:2]), default=0)
    c = 0
    while c < width - 1:
        a, b = grid.text(0, c).casefold(), grid.text(0, c + 1).casefold()
        if a.startswith("індив") and b.startswith("пара"):
            pairs.append((c, c + 1))
            c += 2
        else:
            c += 1
    if len(pairs) < 32:
        raise LayoutError(
            "Не знайшла колонок «Індив / Пара/група» для всіх днів. "
            "Перевірте, що вкладка має ту саму форму, що й зразок."
        )
    plan_idx = next((i for i, (ci, _) in enumerate(pairs) if grid.text(1, ci).casefold().startswith("план")), None)
    if plan_idx is None:
        plan_idx = 0 if len(pairs) >= 33 else -1
    days = pairs[plan_idx + 1: plan_idx + 32]
    if len(days) < 31:
        raise LayoutError("На вкладці менше 31 дня — форма не схожа на зразок.")
    plan = pairs[plan_idx] if plan_idx >= 0 else None
    totals = pairs[plan_idx + 32] if len(pairs) > plan_idx + 32 else None

    dates: dict[int, date] = {}
    for i, (ci, _) in enumerate(days):
        cell = grid.at(1, ci)
        if cell.number is not None and cell.number > 30000:
            dates[i + 1] = serial_to_date(cell.number)

    first_row = 2
    trial_row = None
    rows: dict[int, str] = {}
    for r in range(first_row, grid.nrows):
        name = grid.text(r, 0)
        if not name:
            continue
        key = normalize(name)
        if key.startswith("пробн"):
            trial_row = r
            break
        if key.startswith("разом"):
            break
        rows[r] = key

    end = (totals[1] if totals else days[-1][1])
    summary_start = next(
        (c for c in range(end + 1, width + 8) if grid.text(0, c).casefold().startswith("зп")), None
    )
    copy_end = (summary_start - 1) if summary_start else end + 2
    # Columns between day 15 and day 16 (the merged «ЗП») are not copied: pasting into a merge breaks it.
    copy_segments = [(0, days[14][1]), (days[15][0], copy_end)]
    return Layout(plan, days, totals, first_row, trial_row, rows, copy_segments, dates)


# --- What the sheet should contain -----------------------------------------------------

@dataclass
class Desired:
    values: dict[tuple[str, str], float] = field(default_factory=lambda: defaultdict(float))
    planned: dict[tuple[str, str], bool] = field(default_factory=dict)
    names: dict[str, tuple[str, str]] = field(default_factory=dict)   # key → (full name, grade)
    missing_pib: set[str] = field(default_factory=set)


def build_desired(lessons: list[Lesson], year: int, month: int, *, planned: bool = True) -> Desired:
    """`planned=False`: unmarked lessons are left out of the day cells (the «план» columns still count the
    whole month — it is the plan); cells we wrote for them before are cleared by sync_month as ours."""
    d = Desired()
    for lesson in lessons:
        if lesson.day.year != year or lesson.day.month != month:
            continue
        if lesson.status == "cancelled" and not lesson.late_paid:
            continue  # cancelled lessons are not written; a late cancellation by the family counts as normal hours
        plan_kind = "g" if lesson.is_group else "i"         # the plan: what was scheduled
        kind = "g" if lesson.paid_as_group else "i"         # day cells: how it was paid (one child came → "i")
        paid = {m.child_id for m in lesson.paid_members()}
        for m in lesson.members:
            if not m.full_name.strip():
                d.missing_pib.add(m.name)
                continue
            key = normalize(m.full_name)
            d.names.setdefault(key, (m.full_name.strip(), m.grade.strip()))
            row_key = TRIAL_KEY if lesson.trial else key
            if not lesson.trial:
                d.values[(key, f"plan_{plan_kind}")] += m.hours
                d.planned.setdefault((key, f"plan_{plan_kind}"), False)
            if m.child_id not in paid or (lesson.planned and not planned):
                continue
            ck = (row_key, f"d{lesson.day.day}{kind}")
            d.values[ck] += m.hours
            d.planned[ck] = d.planned.get(ck, False) or lesson.planned
    for k in list(d.values):
        d.values[k] = round(d.values[k], 2)
    return d


# --- Finding or creating the tab ------------------------------------------------------

def _row2_month(values: list) -> tuple[int, int] | None:
    for v in values[2:]:
        if isinstance(v, (int, float)) and v > 30000:
            d = serial_to_date(v)
            return d.year, d.month
    return None


def find_month_tab(client: GoogleClient, spreadsheet_id: str, year: int, month: int) -> tuple[dict | None, list[dict]]:
    meta = client.sheet_meta(spreadsheet_id)
    tabs = [s["properties"] for s in meta.get("sheets", [])]
    name = MONTHS[month - 1].casefold()
    candidates = [t for t in tabs if t["title"].strip().casefold() in (name, f"{name} {year}")]
    if not candidates:
        return None, tabs
    data = client.values_batch_get(spreadsheet_id, [f"{quote_tab(t['title'])}!A2:CZ2" for t in candidates])
    fallback = None
    for t, vr in zip(candidates, data.get("valueRanges", [])):
        vals = (vr.get("values") or [[]])[0]
        ym = _row2_month(vals)
        if ym == (year, month):
            return t, tabs
        if ym is None and (fallback is None or t["title"].strip().casefold() == f"{name} {year}"):
            fallback = t
    return fallback, tabs


def _latest_template_tab(client: GoogleClient, spreadsheet_id: str, tabs: list[dict], year: int, month: int) -> dict | None:
    """The previous month, or if it is missing — the latest month tab before the target."""
    month_names = {m.casefold() for m in MONTHS}
    cands = [t for t in tabs if t["title"].strip().casefold().split(" ")[0] in month_names]
    if not cands:
        return None
    data = client.values_batch_get(spreadsheet_id, [f"{quote_tab(t['title'])}!A2:CZ2" for t in cands])
    best, best_key = None, None
    for t, vr in zip(cands, data.get("valueRanges", [])):
        ym = _row2_month((vr.get("values") or [[]])[0])
        if ym is None or ym >= (year, month):
            continue
        if best_key is None or ym > best_key:
            best, best_key = t, ym
    return best or cands[-1]


def _cell_fmt(planned: bool) -> dict:
    return {
        "textFormat": {
            "italic": planned,
            "foregroundColorStyle": {"rgbColor": PLANNED_COLOR if planned else NORMAL_COLOR},
        }
    }


def _grid_range(sheet_id: int, r0: int, r1: int, c0: int, c1: int) -> dict:
    return {"sheetId": sheet_id, "startRowIndex": r0, "endRowIndex": r1, "startColumnIndex": c0, "endColumnIndex": c1}


def prepare_new_month(grid: Grid, layout: Layout, year: int, month: int) -> list[dict]:
    """Requests that turn a copy of the previous month into the new month."""
    sid = grid.sheet_id
    end_row = (layout.trial_row if layout.trial_row is not None else max(layout.rows, default=2)) + 1
    reqs: list[dict] = []
    ndays = last_day(year, month)
    d1i, d1g = layout.day_cols(1)
    reqs.append({"updateCells": {
        "range": _grid_range(sid, 0, 1, 0, 1),
        "rows": [{"values": [{"userEnteredValue": {"stringValue": MONTHS[month - 1]}}]}],
        "fields": "userEnteredValue",
    }})
    for day in range(1, 32):
        ci, cg = layout.day_cols(day)
        if day <= ndays:
            if day != 1:
                reqs.append({"copyPaste": {
                    "source": _grid_range(sid, 0, end_row, d1i, d1g + 1),
                    "destination": _grid_range(sid, 0, end_row, ci, cg + 1),
                    "pasteType": "PASTE_FORMAT",
                }})
            d = date(year, month, day)
            reqs.append({"updateCells": {
                "range": _grid_range(sid, 1, 2, ci, ci + 1),
                "rows": [{"values": [{
                    "userEnteredValue": {"numberValue": date_to_serial(d)},
                    # «01.11, нд» — Google fills in the weekday in the sheet's language
                    "userEnteredFormat": {"numberFormat": {"type": "DATE", "pattern": "dd.mm, ddd"}},
                }]}],
                "fields": "userEnteredValue,userEnteredFormat.numberFormat",
            }})
        else:
            reqs.append({"updateCells": {
                "range": _grid_range(sid, 1, 2, ci, ci + 1),
                "rows": [{"values": [{}]}],
                "fields": "userEnteredValue",
            }})
            reqs.append({"repeatCell": {
                "range": _grid_range(sid, 0, end_row, ci, cg + 1),
                "cell": {"userEnteredFormat": {"backgroundColorStyle": {"rgbColor": MISSING_DAY_BG}}},
                "fields": "userEnteredFormat.backgroundColorStyle",
            }})
    # Clear last month's day and plan numbers (formulas and text are left alone).
    data_cols = [c for pair in layout.days for c in pair] + (list(layout.plan) if layout.plan else [])
    for r in range(layout.first_row, end_row):
        for c in data_cols:
            cell = grid.at(r, c)
            if not cell.formula and cell.number is not None:
                reqs.append({"updateCells": {
                    "range": _grid_range(sid, r, r + 1, c, c + 1),
                    "rows": [{"values": [{}]}], "fields": "userEnteredValue",
                }})
    for ci, cg in layout.days:
        reqs.append({"repeatCell": {
            "range": _grid_range(sid, layout.first_row, end_row, ci, cg + 1),
            "cell": {"userEnteredFormat": _cell_fmt(False)}, "fields": TEXT_FIELDS,
        }})
    return reqs


# --- Main flow -------------------------------------------------------------------------

@dataclass
class SheetReport:
    year: int
    month: int
    tab: str = ""
    created_tab: bool = False
    inserted: list[str] = field(default_factory=list)
    written: int = 0
    conflicts: list[str] = field(default_factory=list)
    skipped_deleted: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    missing_pib: list[str] = field(default_factory=list)
    sheet_total: float | None = None
    rate_changes: list[str] = field(default_factory=list)   # «інд. 250 → 300»: the month's rates written in

    def as_dict(self) -> dict:
        return self.__dict__.copy()


def _owned(conn: sqlite3.Connection, user_id: int, spreadsheet_id: str, tab_id: int) -> dict[tuple[str, str], float | None]:
    return {
        (r["row_key"], r["col_key"]): r["value"]
        for r in conn.execute(
            "SELECT row_key, col_key, value FROM sheet_cells WHERE user_id=? AND sheet_id=? AND tab_id=?",
            (user_id, spreadsheet_id, tab_id),
        )
    }


def _same(a: float | None, b: float | None) -> bool:
    if a is None or b is None:
        return a is None and b is None
    return abs(a - b) < 1e-6


def _read(client: GoogleClient, spreadsheet_id: str, title: str) -> Grid:
    return parse_grid(client.sheet_grid(spreadsheet_id, f"{quote_tab(title)}!A1:{col_letter(MAX_COL)}{MAX_ROW}"))


def sync_month(
    conn: sqlite3.Connection,
    client: GoogleClient,
    user: sqlite3.Row,
    spreadsheet_id: str,
    lessons: list[Lesson],
    year: int,
    month: int,
    *,
    force: bool = False,
    planned: bool = True,
) -> SheetReport:
    rep = SheetReport(year, month)
    desired = build_desired(lessons, year, month, planned=planned)
    rep.missing_pib = sorted(desired.missing_pib)

    tab, tabs = find_month_tab(client, spreadsheet_id, year, month)
    if tab is None:
        src = _latest_template_tab(client, spreadsheet_id, tabs, year, month)
        if src is None:
            raise LayoutError("У таблиці немає жодної вкладки-місяця, з якої можна зробити копію.")
        used = {t["title"].strip().casefold() for t in tabs}
        name = MONTHS[month - 1] if MONTHS[month - 1].casefold() not in used else f"{MONTHS[month - 1]} {year}"
        res = client.batch_update(spreadsheet_id, [{"duplicateSheet": {
            "sourceSheetId": src["sheetId"], "insertSheetIndex": src["index"] + 1, "newSheetName": name,
        }}])
        new_props = res["replies"][0]["duplicateSheet"]["properties"]
        grid = _read(client, spreadsheet_id, new_props["title"])
        layout = detect_layout(grid)
        client.batch_update(spreadsheet_id, prepare_new_month(grid, layout, year, month))
        conn.execute(
            "DELETE FROM sheet_cells WHERE user_id=? AND sheet_id=? AND tab_id=?",
            (user["id"], spreadsheet_id, new_props["sheetId"]),
        )
        rep.created_tab = True
        tab = new_props
    rep.tab = tab["title"]

    grid = _read(client, spreadsheet_id, tab["title"])
    layout = detect_layout(grid)
    sid = grid.sheet_id
    owned = _owned(conn, user["id"], spreadsheet_id, sid)

    # 1. New students go before «Пробне». A row we have seen and a person deleted is not brought back.
    row_keys = {k for (k, _c) in desired.values if k != TRIAL_KEY}
    to_insert = []
    for key in sorted(row_keys, key=lambda k: desired.names[k][0].casefold()):
        if layout.find_row(key) is not None:
            continue
        if (key, ROW_SEEN) in owned:
            rep.skipped_deleted.append(desired.names[key][0])
            continue
        to_insert.append(key)
    if to_insert:
        client.batch_update(spreadsheet_id, _insert_rows(grid, layout, [desired.names[k] for k in to_insert]))
        rep.inserted = [desired.names[k][0] for k in to_insert]
        grid = _read(client, spreadsheet_id, tab["title"])
        layout = detect_layout(grid)

    # 2. Cells.
    ndays = last_day(year, month)
    targets: dict[tuple[str, str], tuple[int, int]] = {}
    keys_for_rows = row_keys | {k for (k, _c) in owned if k not in (TRIAL_KEY,)} | {TRIAL_KEY}
    for key in keys_for_rows:
        r = layout.trial_row if key == TRIAL_KEY else layout.find_row(key)
        if r is None:
            continue
        for day in range(1, ndays + 1):
            ci, cg = layout.day_cols(day)
            targets[(key, f"d{day}i")] = (r, ci)
            targets[(key, f"d{day}g")] = (r, cg)
        if layout.plan and key != TRIAL_KEY:
            targets[(key, "plan_i")] = (r, layout.plan[0])
            targets[(key, "plan_g")] = (r, layout.plan[1])
    if any(k[0] == TRIAL_KEY for k in desired.values) and layout.trial_row is None:
        rep.warnings.append("Немає рядка «Пробне» — пробні уроки не записано.")

    reqs: list[dict] = []
    record: dict[tuple[str, str], float | None] = {}
    for (key, ck), (r, c) in targets.items():
        want = desired.values.get((key, ck))
        want = want if want else None
        planned = desired.planned.get((key, ck), False) and not ck.startswith("plan")
        cell = grid.at(r, c)
        cur = cell.number
        last = owned.get((key, ck))
        if cell.formula or (not cell.empty and cur is None):
            if want is not None:
                rep.conflicts.append(f"{grid.text(r, 0)}: {a1(r, c)} — там формула або текст, не змінено")
            continue
        if _same(cur, want):
            if want is not None:
                record[(key, ck)] = want
                if not ck.startswith("plan") and cell.italic != planned:
                    reqs.append(_write(sid, r, c, want, planned))
            continue
        mine = (key, ck) in owned and _same(cur, last)
        if cur is None or mine or force:
            reqs.append(_write(sid, r, c, want, planned))
            rep.written += 1
            record[(key, ck)] = want
        elif want is not None:
            # Empty in the journal but a manual number in the cell — just leave it, without noise in the report.
            label = "план" if ck.startswith("plan") else f"{ck[1:-1]} число"
            rep.conflicts.append(
                f"{grid.text(r, 0)}, {label}: у таблиці {_h(cur)}, у журналі {_h(want)} — ручне значення залишено"
            )
    month_rates = rates_mod.for_month(conn, user, year, month)
    reqs += _rate_requests(grid, month_rates, rep)
    client.batch_update(spreadsheet_id, reqs)

    # 3. Remember what is ours.
    conn.execute("BEGIN")
    try:
        for (key, ck), value in record.items():
            conn.execute(
                "INSERT OR REPLACE INTO sheet_cells(user_id, sheet_id, tab_id, row_key, col_key, value) VALUES (?,?,?,?,?,?)",
                (user["id"], spreadsheet_id, sid, key, ck, value),
            )
        for (key, ck) in targets:
            if (key, ck) in owned and (key, ck) not in record:
                cell = grid.at(*targets[(key, ck)])
                if cell.empty or _same(cell.number, owned[(key, ck)]):
                    conn.execute(
                        "DELETE FROM sheet_cells WHERE user_id=? AND sheet_id=? AND tab_id=? AND row_key=? AND col_key=?",
                        (user["id"], spreadsheet_id, sid, key, ck),
                    )
        for key in desired.names:
            if layout.find_row(key) is not None:
                conn.execute(
                    "INSERT OR IGNORE INTO sheet_cells(user_id, sheet_id, tab_id, row_key, col_key, value) VALUES (?,?,?,?,?,NULL)",
                    (user["id"], spreadsheet_id, sid, key, ROW_SEEN),
                )
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise

    # 4. Check.
    check = _read(client, spreadsheet_id, tab["title"])
    _check(check, rep, month_rates)
    return rep


RATE_KINDS = ("інд.", "груп.", "інд. (16–31)", "груп. (16–31)")   # the numbers after «Оплата заняття»


def _rate_cells(grid: Grid) -> tuple[int, int] | None:
    """Row and first column of the rates after the «Оплата заняття» label in the pay block."""
    for r, row in enumerate(grid.cells):
        for c in range(len(row)):
            if grid.text(r, c).casefold().startswith("оплата заняття"):
                return r, c + 1
    return None


def _rate_requests(grid: Grid, month_rates: rates_mod.Rates, rep: SheetReport) -> list[dict]:
    """The sheet's pay formulas multiply hours by the rates in «Оплата заняття»; the journal keeps them equal to
    the month's rates (rates.py). Only a number is replaced by a number: formulas, text and empty cells stay."""
    pos = _rate_cells(grid)
    if pos is None:
        return []
    r, c0 = pos
    want = (month_rates.ind, month_rates.grp, month_rates.ind, month_rates.grp)
    reqs: list[dict] = []
    changed: dict[str, str] = {}
    for i, w in enumerate(want):
        cell = grid.at(r, c0 + i)
        if cell.formula or cell.number is None or _same(cell.number, w):
            continue
        reqs.append({"updateCells": {
            "range": _grid_range(grid.sheet_id, r, r + 1, c0 + i, c0 + i + 1),
            "rows": [{"values": [{"userEnteredValue": {"numberValue": w}}]}],
            "fields": "userEnteredValue",
        }})
        kind = RATE_KINDS[i % 2]
        changed.setdefault(kind, f"{kind} {_h(cell.number)} → {_h(w)}")
    rep.rate_changes = list(changed.values())
    return reqs


def _h(v: float | None) -> str:
    if v is None:
        return "порожньо"
    return (f"{v:.2f}".rstrip("0").rstrip(".")).replace(".", ",")


def _write(sid: int, r: int, c: int, value: float | None, planned: bool) -> dict:
    cell: dict = {"userEnteredFormat": _cell_fmt(planned and value is not None)}
    if value is not None:
        cell["userEnteredValue"] = {"numberValue": value}
    return {"updateCells": {
        "range": _grid_range(sid, r, r + 1, c, c + 1),
        "rows": [{"values": [cell]}],
        "fields": "userEnteredValue," + TEXT_FIELDS,
    }}


def _insert_rows(grid: Grid, layout: Layout, people: list[tuple[str, str]]) -> list[dict]:
    sid = grid.sheet_id
    if layout.trial_row is not None:
        at = layout.trial_row
    else:
        at = (max(layout.rows) + 1) if layout.rows else layout.first_row
    source = at - 1 if (at - 1) in layout.rows else (layout.trial_row if layout.trial_row is not None else at - 1)
    reqs: list[dict] = []
    for i, (pib, grade) in enumerate(people):
        row = at + i
        src = source + i if source < at else source + i + 1  # the «Пробне» row shifts down
        reqs.append({"insertDimension": {
            "range": {"sheetId": sid, "dimension": "ROWS", "startIndex": row, "endIndex": row + 1},
            "inheritFromBefore": row > layout.first_row,
        }})
        for c0, c1 in layout.copy_segments:
            reqs.append({"copyPaste": {
                "source": _grid_range(sid, src, src + 1, c0, c1 + 1),
                "destination": _grid_range(sid, row, row + 1, c0, c1 + 1),
                "pasteType": "PASTE_NORMAL",
            }})
            values = []
            for c in range(c0, c1 + 1):
                cell = grid.at(source, c)  # formulas are detected from the source row of the grid we read
                if c == 0:
                    values.append({"userEnteredValue": {"stringValue": pib}})
                elif c == 1:
                    values.append({"userEnteredValue": _grade_value(grade)} if grade else {})
                elif cell.formula:
                    values.append(None)
                else:
                    values.append({"userEnteredFormat": _cell_fmt(False)})
            # Formulas stay as copied, the rest is cleared.
            start = c0
            run: list[dict] = []
            for offset, v in enumerate(values + [None]):
                if v is None:
                    if run:
                        reqs.append({"updateCells": {
                            "range": _grid_range(sid, row, row + 1, start, start + len(run)),
                            "rows": [{"values": run}],
                            "fields": "userEnteredValue," + TEXT_FIELDS,
                        }})
                    run, start = [], c0 + offset + 1
                else:
                    run.append(v)
    return reqs


def _grade_value(grade: str) -> dict:
    try:
        return {"numberValue": float(grade.replace(",", "."))}
    except ValueError:
        return {"stringValue": grade}


def _check(grid: Grid, rep: SheetReport, month_rates: rates_mod.Rates) -> None:
    for r, row in enumerate(grid.cells):
        for c, cell in enumerate(row):
            txt = cell.formatted or (cell.value if isinstance(cell.value, str) else "")
            if isinstance(txt, str) and txt.strip().upper().startswith(ERRORS):
                rep.errors.append(f"{a1(r, c)}: {txt.strip()}")
            label = grid.text(r, c).casefold()
            if label.startswith("всього:"):
                for cc in range(c + 1, c + 4):
                    if grid.at(r, cc).number is not None:
                        rep.sheet_total = grid.at(r, cc).number
                        break
                else:
                    rep.errors.append(f"{a1(r, c)}: біля «Всього:» немає суми")
            if label.startswith("оплата заняття"):
                want = (month_rates.ind, month_rates.grp, month_rates.ind, month_rates.grp)
                for i, w in enumerate(want):
                    n = grid.at(r, c + 1 + i).number
                    if n is not None and abs(n - w) > 1e-6:
                        rep.warnings.append(f"У таблиці ставка {RATE_KINDS[i]} {_h(n)}, у журналі {_h(w)}")
    if rep.sheet_total is None and not any("Всього" in e for e in rep.errors):
        rep.warnings.append("Не знайшла клітинку «Всього:» з ЗП за місяць")
