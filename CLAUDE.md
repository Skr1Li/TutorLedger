# TutorLedger — notes for Claude

Lesson journal for tutors of a math center (users write Ukrainian; UI and docs are Ukrainian,
**commit messages are English**). Commit as you go.

## What it does
Google Calendar (one-way) → journal (mark done/cancelled, topics, group attendance, pay) → the tutor's
existing Google Sheet "Облік уроків". Multi-user: Google OAuth login (plain Gmail accounts, allowlist),
admins manage access, rates, see everyone's pay and can view journals read-only.

## Stack / layout
- Python 3.13, FastAPI + Jinja templates + vanilla JS, SQLite (WAL, synchronous=NORMAL — runs from a
  USB flash drive on Debian). No ORM, no Google SDK (httpx REST in `tutorledger/google.py`).
- `ledger.py` domain: titles → children, merge, `load_lessons`, pay rules, month report, export rows.
- `titles.py` parses event titles ("Давід, Поліна та Богдан", "Ірина (1,5 год)", "Пробне: …").
- `calendar_sync.py` window = prev..next month. Events missing from calendar get `removed=1`; marks kept.
- `sheets.py` writes into the center's real layout (see below). `template.py` builds a new sheet in the
  same layout. `jobs.py` glues calendar+sheet+report log; `run_scheduled` = 15th / last day ≥22:00 Kyiv.
- `demo.py` + `tutorledger demo`: local demo without Google (seeded lessons, in-memory sheet via
  `fake_google.py`, `/demo/login`, `/demo/sheet` preview). Only active with `Settings.demo`.
- `cli.py`: `serve`, `demo`, `cron` (systemd timer 22:30 Europe/Kyiv), `sync-now EMAIL`.
- `deploy/`: systemd units, timer, `install.sh` (→ /opt/tutorledger), cloudflared sample. `DEPLOY.md`.

## Real sheet layout (decided with the user: keep the center's existing form, not the original spec)
Month tab named "Листопад" (no year; "Листопад 2027" only on name clash). Row1: A1 month,
pairs "Індив | Пара/група"; row2: "ПІБ | Клас | план" + day dates. Columns: C/D plan, E..AH days 1–15,
AI:AJ "ЗП" separator (merged in some tabs), AK..BP days 16–31, BQ/BR totals (formulas), BS "ЗВІТИ",
BT "Графік", BU..BY ЗП block (rates in row "Оплата заняття", total in "Всього:"). Rows: students by ПІБ,
then "Пробне". Plus tab "Дані про учнів". Layout is *detected* from headers (`detect_layout`), rows are
matched by normalized ПІБ (prefix match allowed: "… БО").

Safety rules in `sync_month`: never delete rows/tabs; only overwrite a cell if empty or equal to what we
wrote last time (`sheet_cells` table) unless `force`; never touch formulas/text; a row we saw and the
user deleted is not re-added; planned (unmarked) lessons = blue italic.

## Tests
`uv run pytest` (uv binary on this Mac: `~/Library/Python/3.13/bin/uv`). `tests/fake_google.py` is an
in-memory Sheets/Calendar fake. Real example sheet (contains children's personal data!) must never be
committed — only test against it locally from a scratch copy.

## Open items
- Not deployed yet. User has SSH to the server but no domain → DEPLOY.md offers Tailscale Funnel
  (no domain) or Cloudflare Tunnel (needs a domain).
- Google OAuth app must be published "In production" (Testing mode kills refresh tokens after 7 days).
- Not verified against live Google APIs yet (formula syntax en_US via API, date pattern "dd.mm, ddd").

## Decided with the user, not implemented yet
- Late cancellation by the student is paid in full (2026-11-28). Changes the original rule "cancelled = never
  paid". Open: same for parents? does it go into the sheet as a normal day cell?
- Admin ideas under discussion (not approved): price split parent price / teacher pay / school share,
  payroll status per teacher + payment details (encrypted, masked), richer admin stats.
