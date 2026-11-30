# TutorLedger — «Журнал уроків»

A lesson journal for the tutors of a small math tutoring center. Tutors already plan lessons in
Google Calendar, and the center tracks hours and pay in a hand-filled Google Sheet. TutorLedger
connects the two: it reads the calendar, lets a tutor mark each lesson with one tap, calculates
pay, and fills in the center's **existing** spreadsheet in its exact layout. Nobody types hours by
hand any more.

The UI is in Ukrainian. The app runs for the center as a pilot, on an old laptop in Docker.

![Weekly schedule](docs/screenshots/schedule.png)

| Month report with per-child copy lines | Admin dashboard (dark theme) |
|---|---|
| ![Month](docs/screenshots/month.png) | ![Admin](docs/screenshots/admin.png) |

| A tutor's month, laid out like the sheet | The tutor's Google Sheet after an update |
|---|---|
| ![Tutor load](docs/screenshots/load.png) | ![Sheet](docs/screenshots/sheet.png) |

![Mobile: schedule, month (dark), appearance settings](docs/screenshots/mobile.png)

<sub>Screenshots come from the built-in demo mode. All names are fictional.</sub>

## Features

**For tutors**
- Week and month schedule from one or several chosen Google Calendars. Personal calendars stay hidden.
- One-tap marks: *done* or *cancelled* (who cancelled, and whether it was late). Group lessons have
  per-child attendance.
- Topic, homework, notes and a plan for next time. A "last time" card shows before each lesson.
- Children are recognised from free-form event titles (`Давід, Поліна та Богдан`, `Ірина (1,5 год)`,
  `Пробне: Олег`). Names can be merged, coloured or hidden, and get a full name and grade.
- Month page with dates, hours and amounts. Each child has a copy line ready to paste into a chat:
  `Шевченко Ірина Василівна, 11 кл. інд.: 3, 6, 10 — 4,5 год — 1 125 грн`.
- Trial lessons have a trial profile and a "became a regular student" step.
- Online/offline format, and links to the meeting and the board (Meet, Zoom, Miro…) taken from the calendar.
- Installable PWA. Pages work offline, and marks made offline are queued and sent later.
- Light, dark or automatic theme, chosen per device.
- Telegram-style "Devices" page: every signed-in device with browser and last activity; end any
  session or all other sessions at once.

**For admins**
- Allowlist of Google accounts and roles.
- Per-tutor rates and school share. The parent price is derived from them.
- School statistics: KPIs, a "when is the center busy" heatmap in lessons per week, a 6-month trend, cancellations by
  who cancelled, trial conversion and average group size.
- Payroll per month: accrued, paid and remaining, with payout records. Payout details are
  stored encrypted and visible to admins only.
- "Needs attention" board: unmarked lessons per tutor, students who stopped coming, frequent cancellations.
- Per-tutor month view laid out like the sheet tab, busy-hours heatmaps (school and per tutor), payroll
  CSV export and a change log of lesson marks.
- Admins can open any tutor's journal with full edit rights (everything except choosing the
  tutor's calendars); their marks are labelled as made by an admin.

**Google Sheets sync**
- Writes into each tutor's existing "Облік уроків" sheet in the center's own layout, or creates
  a new sheet with that layout.
- Runs automatically on the 15th and the last day of the month after 22:00 (Kyiv time), or on
  demand. Every run is kept in an update history.

**Scale.** Sized for a center of 30+ tutors: search and sort in the tutors table, a compact tutor
picker, long lists folded to five items. With 30 tutors and a year of history (22 000 lessons) the
admin statistics page renders in about 0.4 s on a laptop.

## How it works

```mermaid
flowchart LR
    Cal[Google Calendar] -- "read-only sync<br/>prev..next month" --> App
    subgraph Server["Old laptop · Docker"]
        TS[Tailscale Funnel<br/>HTTPS] --> App[FastAPI app<br/>Jinja + vanilla JS]
        App <--> DB[(SQLite WAL)]
        Sch[Scheduler<br/>sheets: 15th & last day 22:00<br/>DB backup: nightly] --> DB
        Bk[rclone backup<br/>every 6 h]
    end
    DB -. "SQLite backup API" .-> Bk
    Bk -- "drive.file scope, 30 days" --> Drive[Google Drive]
    App -- "batchUpdate<br/>never overwrites human edits" --> Sheet[Tutor's Google Sheet]
    Sch --> Sheet
    Users((Tutors & admins)) --> TS
```

## Engineering notes

- **A sheet sync that respects people.** The layout is detected from header rows, not hard-coded.
  Rows are matched by normalised full name. The app keeps a ledger of every value it wrote
  (`sheet_cells`) and only overwrites a cell that is empty or still holds its own value. Formulas,
  text and manual numbers are never touched. Rows and tabs are never deleted, and a row a person
  deleted is not re-added. A new month tab is a copy of the previous one. Planned (unmarked)
  lessons are written in blue italics.
- **Fuzzy name matching.** Calendar names like "Аня 8 клас" are linked to official full names in
  the sheet. Matching handles Ukrainian diminutives (Аня→Анна, Саша→Олександр), letter folding
  (и/і, є/е) and surname, first name and grade scoring. Only unambiguous, short titles are
  accepted automatically, and the rest go to a review page.
- **Pay rules as data.** Teacher rate per hour per child, school share per teacher, and a parent
  price of `rate / (1 − share)` rounded to whole hryvnias. A late cancellation by a student or
  parent is paid in full. A cancellation by the teacher is not paid.
- **Built for a USB 2.0 flash drive.** SQLite runs in WAL mode with `synchronous=NORMAL` and writes
  only when something changed. There is no ORM and no Google SDK: plain REST calls go through
  `httpx`. The Docker image is a small single stage, the containers are read-only, and logs are capped.
- **Design.** One stylesheet with light and dark tokens; the theme choice is a cookie, so the
  server renders it without a flash. A hand-drawn SVG icon sprite replaces emoji. Chart colours were
  checked for colour-blind separation, and the heatmap turns 90° to fit a phone.
- **Security.**
  - Sign-in is Google OAuth (with a `state` check) against an allowlist.
  - The session cookie is signed and set to `HttpOnly`, `Secure` and `SameSite=Lax`. POST requests
    must come from the app's own origin.
  - Sessions are also tracked server-side (only a SHA-256 of the token is stored), so signing out or
    ending a session from another device revokes that cookie for good. A login lasts 60 days from the
    last visit.
  - Responses carry CSP `frame-ancestors`, HSTS and `nosniff` headers.
  - Every query is scoped to the owning tutor.
  - Refresh tokens and payout details are encrypted at rest (Fernet).
  - The server has no open ports: Tailscale Funnel terminates HTTPS.
- **Tests.** 61 pytest tests run against in-memory fakes of the Calendar and Sheets APIs: the sheet
  layouts, title parsing, name matching, pay rules, access control, sessions, admin reports and security headers.

## Tech stack

Python 3.13 · FastAPI · Jinja2 · vanilla JS (PWA, service worker) · SQLite · httpx ·
cryptography (Fernet) · Google OAuth 2.0, Calendar API and Sheets API · Docker Compose ·
Tailscale Funnel · rclone · uv · pytest

## Run it locally

The demo mode needs no Google account. It loads seeded lessons and an in-memory spreadsheet:

```bash
uv sync
uv run tutorledger demo --reset                  # open http://localhost:8000
uv run tutorledger demo --reset --teachers 30    # a large center with 30 fictional tutors
uv run pytest
```

For a real setup (Google Cloud OAuth client, `.env`, Docker + Tailscale Funnel), see
[DEPLOY.md](DEPLOY.md). It is written in Ukrainian.

## Project layout

```
tutorledger/
  app.py            routes, auth, access control
  ledger.py         domain: lessons, children, pay rules, month report
  titles.py         event-title parser
  calendar_sync.py  Google Calendar → journal (one-way)
  sheets.py         layout detection and safe sheet sync
  template.py       creates a new sheet in the center's layout
  matching.py       calendar names ↔ full names in the sheet
  stats.py          statistics, payroll, heatmaps, "needs attention", tutor month grid
  sessions.py       server-side sessions (devices)
  demo.py           demo data (any number of fictional tutors) + fake_google.py
  jobs.py, cli.py   scheduled updates, CLI (serve / scheduler / demo / sync-now)
  google.py         minimal OAuth / Calendar / Sheets REST client
  templates/, static/  Jinja pages (_icons.html = SVG sprite), CSS, JS, service worker
tests/              pytest + in-memory Google fakes
deploy/             Tailscale serve config, rclone backup script, systemd units
```

---

**Українською.** Журнал уроків для репетиторів математичного центру. Він бере розклад із Google
Календаря, дає позначати уроки, рахує ЗП й оплату батьків і сам заповнює наявну Google Таблицю
«Облік уроків» у формі центру. Розгортання описано в [DEPLOY.md](DEPLOY.md).
