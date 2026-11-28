"""Google Sheets і Calendar у пам'яті: для тестів і демо-режиму (лише те, чим користується застосунок)."""
from __future__ import annotations

import copy
import re


def _parse_a1_tab(a1: str) -> str:
    m = re.match(r"^'((?:[^']|'')*)'!", a1)
    return m.group(1).replace("''", "'") if m else a1.split("!")[0]


class FakeSheets:
    def __init__(self):
        self.tabs: dict[int, dict] = {}   # sheetId → {title, index, cells{(r,c): dict}}
        self.next_id = 5000
        self.event_list: list[dict] = []
        self.calendars_list = [{"id": "cal1", "summary": "Уроки", "primary": True}]

    # --- Calendar ---
    def calendars(self):
        return self.calendars_list

    def events(self, calendar_id, time_min, time_max):
        return [e for e in self.event_list
                if e.get("_cal", calendar_id) == calendar_id and time_min <= e["start"]["dateTime"] < time_max]

    # --- helpers ---
    def tab(self, title: str) -> dict:
        for t in self.tabs.values():
            if t["title"] == title:
                return t
        raise KeyError(title)

    def value(self, title: str, a1: str):
        m = re.match(r"([A-Z]+)(\d+)", a1)
        col = 0
        for ch in m.group(1):
            col = col * 26 + (ord(ch) - 64)
        cell = self.tab(title)["cells"].get((int(m.group(2)) - 1, col - 1), {})
        return cell.get("v")

    def cell(self, title: str, a1: str) -> dict:
        m = re.match(r"([A-Z]+)(\d+)", a1)
        col = 0
        for ch in m.group(1):
            col = col * 26 + (ord(ch) - 64)
        return self.tab(title)["cells"].get((int(m.group(2)) - 1, col - 1), {})

    def set(self, title: str, a1: str, v):
        m = re.match(r"([A-Z]+)(\d+)", a1)
        col = 0
        for ch in m.group(1):
            col = col * 26 + (ord(ch) - 64)
        self.tab(title)["cells"].setdefault((int(m.group(2)) - 1, col - 1), {})["v"] = v

    @staticmethod
    def _apply(cell: dict, data: dict, fields: str) -> None:
        fl = fields.split(",")
        if "userEnteredValue" in fl or "*" in fl:
            uv = data.get("userEnteredValue", {})
            cell.pop("v", None)
            cell.pop("f", None)
            if "formulaValue" in uv:
                cell["f"] = uv["formulaValue"]
            elif "numberValue" in uv:
                cell["v"] = uv["numberValue"]
            elif "stringValue" in uv:
                cell["v"] = uv["stringValue"]
        fmt = data.get("userEnteredFormat", {})
        tf = fmt.get("textFormat", {})
        if any(f.startswith("userEnteredFormat.textFormat") for f in fl) or "*" in fl:
            cell["italic"] = bool(tf.get("italic"))
            cell["fg"] = (tf.get("foregroundColorStyle") or {}).get("rgbColor")
        if "userEnteredFormat.backgroundColorStyle" in fl:
            cell["bg"] = (fmt.get("backgroundColorStyle") or {}).get("rgbColor")
        elif "*" in fl and "backgroundColor" in fmt:
            cell["bg"] = fmt["backgroundColor"]
        if "userEnteredFormat.numberFormat" in fl or "*" in fl:
            if "numberFormat" in fmt:
                cell["nf"] = fmt["numberFormat"].get("type")

    # --- Sheets API ---
    def create_spreadsheet(self, body):
        for s in body["sheets"]:
            p = s["properties"]
            cells = {}
            for block in s.get("data", []):
                for r, rd in enumerate(block.get("rowData", [])):
                    for c, v in enumerate(rd.get("values", [])):
                        if v:
                            cell = {}
                            self._apply(cell, v, "*")
                            if cell.get("v") is not None or cell.get("f") or cell.get("bg"):
                                cells[(r, c)] = cell
            self.tabs[p["sheetId"]] = {"title": p["title"], "index": p.get("index", 0), "cells": cells}
        return {"spreadsheetId": "sheet123"}

    def sheet_meta(self, _sid):
        return {"sheets": [{"properties": {"sheetId": k, "title": t["title"], "index": t["index"]}}
                           for k, t in sorted(self.tabs.items(), key=lambda kv: kv[1]["index"])]}

    def sheet_grid(self, _sid, a1):
        t = self.tab(_parse_a1_tab(a1))
        sid = next(k for k, v in self.tabs.items() if v is t)
        maxr = max((r for r, _ in t["cells"]), default=0)
        rows = []
        for r in range(maxr + 1):
            maxc = max((c for rr, c in t["cells"] if rr == r), default=-1)
            vals = []
            for c in range(maxc + 1):
                cell = t["cells"].get((r, c), {})
                v: dict = {}
                if cell.get("f"):
                    v["userEnteredValue"] = {"formulaValue": cell["f"]}
                    v["effectiveValue"] = {"numberValue": 0}
                elif cell.get("v") is not None:
                    key = "numberValue" if isinstance(cell["v"], (int, float)) else "stringValue"
                    v["userEnteredValue"] = {key: cell["v"]}
                    v["effectiveValue"] = {key: cell["v"]}
                    v["formattedValue"] = str(cell["v"])
                v["effectiveFormat"] = {"textFormat": {"italic": cell.get("italic", False)},
                                        "numberFormat": {"type": cell.get("nf", "NUMBER")}}
                vals.append(v)
            rows.append({"values": vals})
        return {"sheets": [{"properties": {"sheetId": sid, "title": t["title"]}, "data": [{"rowData": rows}]}]}

    def values_batch_get(self, _sid, ranges):
        out = []
        for a1 in ranges:
            t = self.tab(_parse_a1_tab(a1))
            maxc = max((c for r, c in t["cells"] if r == 1), default=-1)
            row = [t["cells"].get((1, c), {}).get("v", "") for c in range(maxc + 1)]
            out.append({"values": [row]})
        return {"valueRanges": out}

    def batch_update(self, _sid, requests):
        replies = []
        for req in requests:
            (kind, body), = req.items()
            replies.append(getattr(self, "_" + kind)(body) or {})
        return {"replies": replies}

    def _cells(self, sheet_id):
        return self.tabs[sheet_id]["cells"]

    def _updateCells(self, b):
        rg = b["range"]
        cells = self._cells(rg["sheetId"])
        for i, row in enumerate(b["rows"]):
            for j, data in enumerate(row.get("values", [])):
                key = (rg["startRowIndex"] + i, rg["startColumnIndex"] + j)
                cell = cells.setdefault(key, {})
                self._apply(cell, data, b["fields"])

    def _repeatCell(self, b):
        rg = b["range"]
        cells = self._cells(rg["sheetId"])
        for r in range(rg["startRowIndex"], rg["endRowIndex"]):
            for c in range(rg["startColumnIndex"], rg["endColumnIndex"]):
                self._apply(cells.setdefault((r, c), {}), b["cell"], b["fields"])

    def _copyPaste(self, b):
        s, d = b["source"], b["destination"]
        cells = self._cells(s["sheetId"])
        h = s["endRowIndex"] - s["startRowIndex"]
        w = s["endColumnIndex"] - s["startColumnIndex"]
        snapshot = {(i, j): copy.deepcopy(cells.get((s["startRowIndex"] + i, s["startColumnIndex"] + j), {}))
                    for i in range(h) for j in range(w)}
        for (i, j), src in snapshot.items():
            key = (d["startRowIndex"] + i, d["startColumnIndex"] + j)
            if b["pasteType"] == "PASTE_FORMAT":
                dst = cells.setdefault(key, {})
                for k in ("italic", "fg", "bg", "nf"):
                    if k in src:
                        dst[k] = src[k]
            else:
                cells[key] = src

    def _insertDimension(self, b):
        rg = b["range"]
        cells = self._cells(rg["sheetId"])
        n = rg["endIndex"] - rg["startIndex"]
        moved = {}
        for (r, c), v in cells.items():
            moved[(r + n, c) if r >= rg["startIndex"] else (r, c)] = v
        cells.clear()
        cells.update(moved)

    def _duplicateSheet(self, b):
        src = self.tabs[b["sourceSheetId"]]
        nid = self.next_id
        self.next_id += 1
        for t in self.tabs.values():
            if t["index"] >= b["insertSheetIndex"]:
                t["index"] += 1
        self.tabs[nid] = {"title": b["newSheetName"], "index": b["insertSheetIndex"], "cells": copy.deepcopy(src["cells"])}
        return {"duplicateSheet": {"properties": {"sheetId": nid, "title": b["newSheetName"], "index": b["insertSheetIndex"]}}}
