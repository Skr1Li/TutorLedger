# TutorLedger — «Журнал уроків»

A lesson journal for the tutors of a small math tutoring center. Tutors already plan lessons in
Google Calendar, and the center tracks hours and pay in a hand-filled Google Sheet. TutorLedger
connects the two: it reads the calendar, lets a tutor mark each lesson with one tap, calculates
pay, and fills in the center's **existing** spreadsheet in its exact layout. Nobody types hours by
hand any more.

The UI is in Ukrainian. The app runs for the center as a pilot, on an old laptop in Docker.
Lessons can also be added in the journal itself, without the calendar.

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
  A «Сьогодні» block on top lists the whole day, with the "last time" card of the next lesson open.
- Lessons without the calendar: add one lesson or a weekly series, add a new student. Marked lessons are
  never moved or deleted.
- One-tap marks: *done* or *cancelled* (who cancelled, and whether it was late). Group lessons have
  per-child attendance and a short report for each child.
- Topic, homework, notes and a plan for next time. A "last time" card shows before each lesson.
- Children are recognised from free-form event titles (`Давід, Поліна та Богдан`, `Ірина (1,5 год)`,
  `Пробне: Олег`). Names can be merged, coloured or hidden, and get a full name and grade.
- Month page with dates, hours and amounts. Each child has a copy line ready to paste into a chat:
  `Шевченко Ірина Василівна, 11 кл. інд.: 3, 6, 10 — 4,5 год — 1 125 грн`.
- Trial lessons have a trial profile and a "became a regular student" step.
- Child page with lessons by month and a profile shared by all the child's tutors. Contacts of the child
  and the family open a «Зв'язатися» sheet: call, Viber, Telegram, WhatsApp, Signal, Instagram, Messenger.
- Tutors of several subjects pick the subject per student or per lesson.
- Online/offline format, and links to the meeting and the board (Meet, Zoom, Miro…) taken from the calendar.
- Installable PWA. Pages work offline, and marks made offline are queued and sent later.
- Light, dark or automatic theme, chosen per device.
- Telegram-style "Devices" page: every signed-in device with browser and last activity; end any
  session or all other sessions at once.

**For admins**
- Allowlist of Google accounts and roles.
- Per-tutor rates and school share. The parent price is derived from them. A rate change applies from
  the 1st of the month it is made in; earlier months keep their rates.
- One school-wide record per child across tutors, with "looks like the same child" hints and merging.
- Hand one lesson, or a child from a given date, over to another tutor.
- School statistics: KPIs, a "when is the center busy" heatmap in lessons per week, a 6-month trend, cancellations by
  who cancelled, trial conversion and average group size.
- Payroll per month: accrued, paid and remaining, with payout records. Payout details are
  stored encrypted and visible to admins only.
- "Needs attention" board: unmarked lessons per tutor, students who stopped coming, frequent cancellations.
- Per-tutor month view laid out like the sheet tab, with what the parents pay per child. Busy-hours heatmaps
  (school and per tutor), payroll CSV export and a change log of lesson marks grouped by sitting.
- Admins can open any tutor's journal with full edit rights (everything except choosing the
  tutor's calendars); their marks are labelled as made by an admin.

**Google Sheets sync**
- Writes into each tutor's existing "Облік уроків" sheet in the center's own layout, or creates
  a new sheet with that layout.
- Runs automatically on the 15th and the last day of the month after 22:00 (Kyiv time), or on
  demand. Every run is kept in an update history.
- Puts the month's rates into the tab's rate cells, so the sheet's own pay formulas agree with the journal.
  Planned lessons can be left out of the sheet.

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
        Sch[Scheduler<br/>sheets: 15th & last day 22:00<br/>DB backup: nightly 00:00] --> DB
        Bk[rclone backup<br/>every 6 h]
        Off[Night power-off<br/>01:00, RTC wake 07:00]
    end
    GH[GitHub Actions<br/>builds the image] -- "ghcr.io" --> Server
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
- **Built for an old laptop.** It started on a USB 2.0 flash drive, where every disk write cost seconds:
  SQLite in WAL mode keeps one idle connection open so a request does not checkpoint, writes happen only
  when something changed, and the image is built by GitHub Actions, so a code change is a pull of less
  than 1 MB. Since December 2026 the server runs from a SATA SSD (`synchronous=FULL`, a deploy takes
  about 15 s). There is no ORM and no Google SDK: plain REST calls go through `httpx`. The Docker image is
  a small single stage, the containers are read-only, and logs are capped. The server powers off at night
  and wakes up by its RTC alarm; open pages say so and keep marks on the phone until it is back.
- **Light on Google quotas.** A sheet update is about ten Sheets requests, and opening the schedule reads the
  calendar at most once per ten minutes per tutor (unless they press «Оновити»). That is far below the per-minute limits even for 30 tutors.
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
  - A strict Content Security Policy: scripts only from the app and with a per-response nonce, no
    inline handlers. HSTS and `nosniff` headers too.
  - Messages after an action travel in the session, never in the URL. Request bodies are capped at 1 MB,
    and bad input gets a 400, not a 500.
  - CSV exports escape cells that a spreadsheet would read as a formula.
  - Every query is scoped to the owning tutor.
  - Refresh tokens and payout details are encrypted at rest (Fernet).
  - The server has no open ports: Tailscale Funnel terminates HTTPS.
- **Tests.** About 130 pytest tests run against in-memory fakes of the Calendar and Sheets APIs: the sheet
  layouts, title parsing, name matching, pay rules and rate history, the student registry and contacts,
  lessons without the calendar, access control, sessions, admin reports and security headers.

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
  rates.py          teacher rates by month (a change applies from the 1st of its month)
  lessons.py        lessons without the calendar, handing lessons and children over
  school.py         school-wide student registry, merging
  contacts.py       family contacts and the links they open (tel:, Viber, Telegram…)
  titles.py         event-title parser
  calendar_sync.py  Google Calendar → journal (one-way)
  sheets.py         layout detection and safe sheet sync
  template.py       creates a new sheet in the center's layout
  matching.py       calendar names ↔ full names in the sheet
  calendars.py      which of a tutor's calendars hold lessons
  stats.py          statistics, payroll, heatmaps, "needs attention", tutor month grid
  sessions.py       server-side sessions (devices)
  demo.py           demo data (any number of fictional tutors) + fake_google.py
  jobs.py, cli.py   scheduled updates, CLI (serve / scheduler / demo / sync-now)
  google.py         minimal OAuth / Calendar / Sheets REST client
  db.py, config.py, crypto.py   schema and migrations, settings, encryption at rest
  templates/, static/  Jinja pages (_icons.html = SVG sprite), CSS, JS, service worker
tests/              pytest + in-memory Google fakes
deploy/             Tailscale serve config, update script, rclone backup, systemd units (boot order, night power-off)
```

---

**Українською.** Журнал уроків для репетиторів математичного центру. Він бере розклад із Google
Календаря (уроки можна додавати й у самому журналі), дає позначати уроки, рахує ЗП й оплату батьків і сам
заповнює наявну Google Таблицю «Облік уроків» у формі центру. Розгортання описано в [DEPLOY.md](DEPLOY.md),
ідеї на майбутнє — в [ROADMAP.md](ROADMAP.md).
