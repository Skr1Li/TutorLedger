"""Google OAuth and REST calls to Calendar and Sheets (via httpx, no heavy SDKs)."""
from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote, urlencode

import httpx

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
USERINFO_URL = "https://openidconnect.googleapis.com/v1/userinfo"
CAL = "https://www.googleapis.com/calendar/v3"
SHEETS = "https://sheets.googleapis.com/v4/spreadsheets"

SCOPES = [
    "openid",
    "email",
    "profile",
    "https://www.googleapis.com/auth/calendar.readonly",
    "https://www.googleapis.com/auth/spreadsheets",
]


class GoogleError(RuntimeError):
    def __init__(self, status: int, message: str):
        super().__init__(f"Google API {status}: {message}")
        self.status = status


class TokenRevoked(GoogleError):
    """Access was revoked or the token expired — the user has to sign in again."""


def auth_url(client_id: str, redirect_uri: str, state: str, login_hint: str | None = None) -> str:
    params = {
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": " ".join(SCOPES),
        "access_type": "offline",
        "include_granted_scopes": "true",
        "prompt": "consent",
        "state": state,
    }
    if login_hint:
        params["login_hint"] = login_hint
    return AUTH_URL + "?" + urlencode(params)


def exchange_code(client_id: str, client_secret: str, redirect_uri: str, code: str) -> dict:
    r = httpx.post(
        TOKEN_URL,
        data={
            "code": code,
            "client_id": client_id,
            "client_secret": client_secret,
            "redirect_uri": redirect_uri,
            "grant_type": "authorization_code",
        },
        timeout=20,
    )
    if r.status_code != 200:
        raise GoogleError(r.status_code, r.text[:300])
    return r.json()


def userinfo(access_token: str) -> dict:
    r = httpx.get(USERINFO_URL, headers={"Authorization": f"Bearer {access_token}"}, timeout=20)
    if r.status_code != 200:
        raise GoogleError(r.status_code, r.text[:300])
    return r.json()


@dataclass
class GoogleClient:
    client_id: str
    client_secret: str
    refresh_token: str
    _access: str | None = None
    _expires: float = 0.0

    def _token(self) -> str:
        if self._access and time.time() < self._expires - 60:
            return self._access
        r = httpx.post(
            TOKEN_URL,
            data={
                "client_id": self.client_id,
                "client_secret": self.client_secret,
                "refresh_token": self.refresh_token,
                "grant_type": "refresh_token",
            },
            timeout=20,
        )
        if r.status_code in (400, 401):
            raise TokenRevoked(r.status_code, r.text[:300])
        if r.status_code != 200:
            raise GoogleError(r.status_code, r.text[:300])
        data = r.json()
        self._access = data["access_token"]
        self._expires = time.time() + float(data.get("expires_in", 3600))
        return self._access

    def request(self, method: str, url: str, **kw: Any) -> Any:
        for attempt in range(3):
            r = httpx.request(
                method, url, headers={"Authorization": f"Bearer {self._token()}"}, timeout=60, **kw
            )
            if r.status_code in (429, 500, 502, 503) and attempt < 2:
                time.sleep(2 * (attempt + 1))
                continue
            if r.status_code == 401:
                self._access = None
                if attempt < 2:
                    continue
            if r.status_code >= 400:
                try:
                    msg = r.json().get("error", {}).get("message", r.text[:300])
                except ValueError:
                    msg = r.text[:300]
                raise GoogleError(r.status_code, msg)
            return r.json() if r.content else {}
        raise GoogleError(500, "забагато повторів")

    # --- Calendar ---------------------------------------------------------
    def calendars(self) -> list[dict]:
        items: list[dict] = []
        token = None
        while True:
            params = {"maxResults": 250, **({"pageToken": token} if token else {})}
            data = self.request("GET", f"{CAL}/users/me/calendarList", params=params)
            items += data.get("items", [])
            token = data.get("nextPageToken")
            if not token:
                return items

    def events(self, calendar_id: str, time_min: str, time_max: str) -> list[dict]:
        items: list[dict] = []
        token = None
        while True:
            params = {
                "timeMin": time_min,
                "timeMax": time_max,
                "singleEvents": "true",
                "showDeleted": "false",
                "maxResults": 2500,
                "orderBy": "startTime",
                **({"pageToken": token} if token else {}),
            }
            data = self.request("GET", f"{CAL}/calendars/{quote(calendar_id, safe='')}/events", params=params)
            items += data.get("items", [])
            token = data.get("nextPageToken")
            if not token:
                return items

    # --- Sheets -----------------------------------------------------------
    def sheet_meta(self, spreadsheet_id: str) -> dict:
        return self.request(
            "GET",
            f"{SHEETS}/{spreadsheet_id}",
            params={"fields": "properties(title,locale),sheets(properties(sheetId,title,index,gridProperties))"},
        )

    def sheet_grid(self, spreadsheet_id: str, a1_range: str) -> dict:
        """Values + formats of one tab (only the fields we need, to keep the response small)."""
        fields = (
            "sheets(properties(sheetId,title),merges,"
            "data(startRow,startColumn,rowData(values("
            "formattedValue,effectiveValue,userEnteredValue,"
            "effectiveFormat(numberFormat(type),textFormat(italic,foregroundColorStyle))))))"
        )
        return self.request(
            "GET",
            f"{SHEETS}/{spreadsheet_id}",
            params={"ranges": a1_range, "includeGridData": "true", "fields": fields},
        )

    def values_batch_get(self, spreadsheet_id: str, ranges: list[str]) -> dict:
        return self.request(
            "GET",
            f"{SHEETS}/{spreadsheet_id}/values:batchGet",
            params=[("ranges", r) for r in ranges] + [("valueRenderOption", "UNFORMATTED_VALUE")],
        )

    def batch_update(self, spreadsheet_id: str, requests: list[dict]) -> dict:
        if not requests:
            return {}
        return self.request("POST", f"{SHEETS}/{spreadsheet_id}:batchUpdate", json={"requests": requests})

    def create_spreadsheet(self, body: dict) -> dict:
        return self.request("POST", SHEETS, json=body)
