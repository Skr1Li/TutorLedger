# TutorLedger — notes for Claude

Lesson journal for tutors of a math center. This file holds the standing rules, the commands and how the code works;
what is going on, what is next and why things were decided is in `PROGRESS.md`.

## Rules
- **Language.** The owner and the users write Ukrainian: answers, UI strings and docs are Ukrainian.
  **Code comments, docstrings, commit messages and this file are English.**
- **Git** (owner's rule 2026-12-09). Commit as you go, on a branch, but never push, open or edit a PR, merge or
  force-push without the owner's explicit OK for that step; one OK covers one step. `main` takes only PRs with a green
  `build`: merge by rebase, then delete the branch locally and on GitHub.
- **Server.** Never deploy, start or restart services or tunnels without the owner's explicit OK, each time anew.
  Live data is read-only unless the owner asks to change it.
- **The repo is PUBLIC** (portfolio): never commit server addresses, tailnet names, emails or real students' names —
  tests and demo use fictional names only. Server-specific details (address, user, neighbours on the box) live in the
  gitignored `CLAUDE.local.md`. Run the `privacy-check` skill before every commit, push and PR.
- **Ideas** wait in `ROADMAP.md` (Ukrainian, for the owner). Don't build any of them before the owner picks it up; when
  one is discussed or decided, update its entry there.

## Project files (owner's rule 2026-12-22)
| File | What is in it | When to update |
|---|---|---|
| `CLAUDE.md` | standing rules and commands | when the same mistake is corrected for the second time |
| `PROGRESS.md` | what is done, what is going on, what is next, which decisions were made and why | at the end of every session |
| `SPEC.md` | one big feature: what we do, what we don't do, when it is done | before starting it |

- `PROGRESS.md`, `SPEC.md` and the working notes in `docs/superpowers/` (design docs, plans) are gitignored because the
  repo is public: never commit them. Both files are in Ukrainian, for the owner.
- `PROGRESS.md` is loaded into every session (imported by `CLAUDE.local.md`). Nobody announces the end of a session, so
  update it before the closing message of every turn that changed code, data, the server or a decision. Keep it to about
  100 lines: when «Зроблено» grows, drop its oldest rows, git log has them.
- `SPEC.md`: fill the form with the owner before a big feature and start only after their OK; small fixes need no spec.
  The step-by-step plan goes to `docs/superpowers/plans/`. When the feature is done, move the text to
  `docs/superpowers/specs/YYYY-MM-DD-<name>.md` and leave the empty form.
- No status or history here: status goes to `PROGRESS.md`, server and deploy notes to `CLAUDE.local.md`.

## Commands
- Tests: `uv run pytest -q` (uv binary on this Mac: `~/Library/Python/3.13/bin/uv`).
- Demo without Google: in an empty scratch folder run `<repo>/.venv/bin/tutorledger demo --port 8002`, then open
  `/demo/login` (`?who=admin` for the admin). Never in the repo folder: its `data-demo/` is an old seed with real surnames.
- After changing dependencies:
  `uv export --frozen --no-dev --no-emit-project --format requirements-txt -o requirements.lock`.
- After changing `app.css` or `app.js`: bump their `?v=` in `base.html` and `sw.js`, and `VERSION` in `sw.js`, or phones
  keep the old files.
- Project skills (`.claude/skills`): `demo-check`, `privacy-check`, `deploy`, `server-status`. No server details or real
  names in them: those come from `CLAUDE.local.md` / the live DB at run time.

## What it does
Google Calendar (one-way) → journal (mark done/cancelled, topics, group attendance, pay) → the tutor's
existing Google Sheet "Облік уроків". Multi-user: Google OAuth login (plain Gmail accounts, allowlist),
admins manage access, rates, see everyone's pay and can open any teacher's journal with FULL edit rights
(marks, students, matching, sheet) except choosing the teacher's calendars; `Ctx.can_edit`, marks record `changed_by`.

## Subjects (step 1 of the school student registry, decided with the user 2026-12-02)
`subjects` (admin edits at /admin/subjects, sees teachers per subject) and `teacher_subjects` (position 0 = main).
A lesson's subject: `marks.subject_id` (mark form) > `titles.subject_id` (students page) > teacher's main subject
(`Lesson.subject*`, `ledger.teacher_subjects`). Controls and chips show only for teachers with 2+ subjects.
`save_mark(subject_id=KEEP)` keeps it on quick marks. Names compared with casefold (SQLite NOCASE is ASCII-only).

## School students (school.py, 2026-12-02)
`students` = one record per child for the whole school (own id); per-teacher `children.student_id` links to it.
Shared profile (`school.SHARED`: ПІБ, grade, school, parents) lives in `students` and is copied into every linked
child (`pull`), so sheets/stats/pages keep reading `children`; level, goals, status stay per teacher. A child is
linked when it gets a ПІБ (manual, match page or `matching.apply_confident`; same normalized ПІБ anywhere = same
student), when a teacher picks a school student (`add_member: "s:<id>"` → `child_for`) or adds a new child (any
teacher can create a student). Write ПІБ/profile only via `school.update_child`: a new ПІБ renames a student only
this teacher has, otherwise relinks (and clears the copied grade/school/contacts — they were the other child's). Admin: /admin/students lists everyone, hints "схоже на одну дитину" (same
surname+name, or short name+grade) and merges (`school.merge`: drop → keep, `merged_into`, one teacher's two
children merged via `merge_children`). Visibility (decided): another teacher's student — name, class, profile;
shared student — own lessons only, other subjects as chips (`other_teachers`). Migration links existing children
with ПІБ once (when the column is added). Rules must stay generic — no tuning to one teacher's way of writing titles.

## Contacts (contacts.py, 2026-12-02)
Profile field `contacts` = JSON list [{who, name, phone, viber, telegram, whatsapp, signal, instagram, facebook, other}],
part of `school.SHARED` (replaced parent_name/parent_phone; those columns stay only as the source of the one-time
move into the first contact). Any teacher of the child sees and edits it; `school.merge`/`merge_children` join lists
(`contacts.union`, same normalized phone = same contact). `contacts.py` is the ONLY place that builds hrefs (tel:,
viber:, https: from parsed parts; unknown text stays a note, never a link); local numbers get `DEFAULT_CC` (+380).
«Зв'язатися»: child page (inline), lesson card in the schedule and the admin month grid — each page renders
`<template id="ct-N">` once per child (`app._contact_book`) and one `<dialog id="contact-sheet">`; the child's own
contact («Учень») goes first. Messenger links can only be checked on a real phone (the pane opens none of them).

## Admin panel (stats.py + templates/admin*.html)
- Wide on computers (step 5 of the design review, 2026-12-09): every admin page is `main.wide` (1280 px; /admin/load
  `wide fit`) so the admin tabs stay in place. From 1100 px: /admin puts the 8 KPIs in one row (`.kpis`), «Потребує
  уваги» beside «Вчителі» and the heatmap beside «Динаміка» (`.admin-cols`); a teacher's page and «Предмети» lay their
  cards in two columns (`.admin-cards`), /admin/students lists in two columns, access and the log keep one
  `.readable` column. Below 1100 px everything stays one column as before.
- /admin: KPIs, "Потребує уваги" (`attention`: unmarked past lessons per teacher, students gone ≥14 days with no
  lessons ahead, ≥2 cancellations/absences in 30 days), teachers table + payroll CSV (/admin/payroll.csv, sums only,
  no bank details), "Коли зайнятий центр" heatmap (`heat_view`: lessons per WEEK, grid transposes on phones).
  Every CSV (payroll, /month/export) writes text cells through `app._csv_text`: text starting with = + - @ gets a
  leading ' so Excel shows it as text (CSV formula injection; found in the 2026-12-02 security audit).
  A rooms/double-booking report existed and was removed at the user's request (2026-11-30) — see git history.
- /admin/load: one teacher's month like the sheet tab (`teacher_grid`, same counting rules as sheets.build_desired)
  + their heatmap. Column «Батьки, грн» = what the parents pay (parent price × hours, `ChildMonth.revenue`), card
  «Оплата батьків» with the school's share; teachers never see parent sums. Wide container (`main.wide fit`, up to 1680 px; from 1100 px tighter columns so a month fits 1280 px — then
  `.lg-wrap.fits` drops the sideways scroll and the date row sticks under the top bar; hover lights up the day's column). Colors --s1/--s2 (validated blue/orange).
- /admin/log: `mark_log` written by `save_mark` only when something actually changed (fields listed in `what`).
  The page folds one person's changes in a row (same day and journal, ≤30 min apart — `stats.log_batches`) into
  one card with status counts and «Показати всі (N)» (asked 2026-12-06: marking a week at once buried the page).
- Built for ~30+ teachers: `teacher_select` macro (a card «Вчитель / name» over the native select; on /admin/load it heads the page, the month beside it — the ‹ › arrows and «5 з 30» were removed 2026-12-09, under the month arrows they confused) instead of chips; teachers
  table has search (client-side) + `?sort=` (stats.TEACHER_SORTS), shows 10 rows then "Показати всіх"; attention
  lists show 5 then a <details>. `tutorledger demo --reset --teachers 30` seeds fictional teachers
  (demo._extra_plan is deterministic; events regenerated on every start). load_lessons memoizes per-title parsing.

## What the parents paid (payments.py, admin only, asked by the owner 2026-12-16)
/admin/payments («Оплати»): owed = `ChildMonth.revenue` from the same month report as /admin and /admin/load. Payer = one
school student across all teachers (`children.student_id`; an unlinked child is its own payer). `parent_payments` rows
(child, amount, date, method, note) carry no month: money covers the oldest unpaid month first, the rest is «наперед», so
monthly, advance and part payments need no settings. `app_settings.parents_since` = the month the accounting starts
(set by `migrate` to the month of the first run, changeable on the page): earlier lessons are never a debt. Payments
count up to now whatever month is shown. `merge_children` moves payments, `is_orphan` keeps a child that has any.
«Нагадати» = a ready text (`payments.reminder`: first name, dates, sums, no surname) to edit and copy; the journal sends
nothing. /admin shows debts of past months only («Борг батьків за минулі місяці»); the running month is not one there.

## Sessions (devices)
`sessions.py` + table `sessions`: cookie holds `uid` + random `sid` token, DB stores only sha256(token).
`ctx()` rejects a cookie whose session row is gone (ended from /sessions or logout) → login. Old cookies
without `sid` are adopted (a row is created) instead of logging people out. `last_seen` is written at most
every minute (`TOUCH_EVERY`; 15 min in the flash era); on that write ctx also touches the session so Starlette re-sends the cookie —
installed Starlette only re-sends it when the session is modified, so without this the 60 days would count
from login, not from the last visit. `/sessions` page lists the viewer's own devices (UA parsed in
`describe`), "end" one / "end all others". Login, rejected cookies and ended sessions are logged at INFO.
New sessions start `used=0` and become 1 on the first request with the cookie; unused ones are deleted after 1 h
(sign-ins whose answer never reached the browser). Signing in again from a browser replaces its old session
(`start(replaces=sid)`). iPadOS Safari sends a Mac UA: app.js sets cookie `tl_ipad=1` (touch screen), stored UA gets
" (iPad)". Login page warns in in-app browsers (`in_app_browser`: iOS "Mobile/<build>" ≠ 15E148 = an app's WKWebView,
e.g. Telegram — those sessions never came back on the server). Logins in one transaction.

## Stack / layout
- Python 3.13, FastAPI + Jinja templates + vanilla JS, SQLite (WAL, synchronous=FULL since the move to a SATA SSD
  on 2026-12-06; NORMAL in the USB flash era). No ORM, no Google SDK (httpx REST in `tutorledger/google.py`).
- Access log (2026-12-06, the owner chose «with IP»): `app.AccessLog` writes one line per request to the container
  log — IP (X-Forwarded-For from Funnel, trusted only from Docker's networks: `FORWARDED_ALLOW_IPS` in the compose
  file), method, path WITHOUT the query string (Google's sign-in code), status, ms; /static/, /healthz, /sw.js skipped.
  uvicorn's access log stays off. Docker keeps 10 MB × 5 for app/scheduler (`x-app-logging`; tailscale's block stays
  as is — changing it recreates tailscale on the next update); /privacy mentions the log.
- `ledger.py` domain: titles → children, merge, `load_lessons`, pay rules, month report, export rows.
- `titles.py` parses event titles ("Давід, Поліна та Богдан", "Ірина (1,5 год)", "Пробне: …"); a comma part that
  starts lowercase is a note, not a child ("Пані Марія, день народження" → one member).
- Match page "не урок — сховати": hides every title containing that name unless another member is a confirmed
  student (has ПІБ / trial / conducted lesson) — so "X, день народження" can be hidden, real groups are kept.
- `calendar_sync.py` window = prev..next month. Events missing from calendar get `removed=1`; marks kept.
- `sheets.py` writes into the center's real layout (see below). `template.py` builds a new sheet in the
  same layout. `jobs.py` glues calendar+sheet+report log; `run_scheduled` = 15th / last day ≥22:00 Kyiv.
- `demo.py` + `tutorledger demo`: local demo without Google (seeded lessons, in-memory sheet via
  `fake_google.py`, `/demo/login`, `/demo/sheet` preview). Only active with `Settings.demo`.
- `cli.py`: `serve`, `demo`, `cron` (systemd timer 22:30 Europe/Kyiv), `scheduler` (Docker: loop every 5 min,
  runs once per report day after 22:00, marker `data/last-auto-run`; nightly SQLite backup just after 00:00
  (before the night power-off; 03:00 until 2026-12-06) to `data/backups/`, keep 30 — 7 in the flash era), `sync-now EMAIL`. Compose profile `backup` = rclone → user's Google Drive (drive.file, 30 days).
- Docker (main way): `Dockerfile`, `docker-compose.yml` (project `journal`: tailscale with Funnel via
  `deploy/tailscale/serve.json` → `http://app:8000`, app, scheduler; no port is published). Secrets: `.env`,
  `tailscale.env`.
  The image is built by GitHub Actions (`.github/workflows/image.yml`: linux/amd64, gha layer cache so the pip layer
  stays byte-identical, PRs build only) → `ghcr.io/skr1li/tutorledger:latest` + `:sha-<short>`; the server only pulls
  (package must be public). `main` is protected by the ruleset «main» (2026-12-02): no force push or deletion, linear
  history, check `build` required — so every PR builds (no paths filter on `pull_request`) and changes reach `main`
  only through a PR; admins may bypass only when merging a PR. Base image pinned by digest in the Dockerfile — bump it deliberately (a new base = the
  server downloads ~120 MB). `JOURNAL_IMAGE` in `.env` overrides the tag (rollback); `build: .` stays as a fallback.
  Image installs `requirements.lock` (pip, hashes) — after changing deps regenerate it:
  `uv export --frozen --no-dev --no-emit-project --format requirements-txt -o requirements.lock`.
  Server disk: a SATA SSD since 2026-12-06. Before that a USB 2.0 stick (writes ~1–3 s each, IO pressure ~50% idle,
  deploys 15–25 min with ~5 min of 502) — the timings and flash notes below are from that era. Keep the image small.
  Each process holds one idle connection (`db.keep_wal`): without it the last connection closing after every
  request checkpointed with fsync and deleted the WAL — Google sign-in took 25–65 s on the flash (2026-12-01).
  SQLite busy timeout is 30 s (`db.BUSY_TIMEOUT`); a still-locked DB shows `busy.html` (503, retry in 10 s; on
  /auth/* → "Увійти ще раз" or "Відкрити журнал"), /api/* gets JSON 503. Other OperationalErrors are re-raised.
  CSS (design review 2026-12-09): font sizes only from the `--fs-*` scale (nothing under 12 px), radii from
  `--radius` / `--radius-sm` / `--radius-xs`; on touch screens (`pointer: coarse`) every tap target is ≥ 44 px;
  the chosen `.seg` item is a solid primary fill. The review and the plan for its steps: docs/superpowers (local).
  Responses are gzipped (GZipMiddleware). Never render per-card copies of long option lists: the students page
  sends "merge with…" lists once in <template> and app.js `fillLazySelect` copies them in when a card opens.
- CSP (2026-12-02): `script-src 'self' 'nonce-…'`, a new nonce per response (`request.state.csp_nonce`, `render()`
  passes `csp_nonce`). Every inline `<script>` needs `nonce="{{ csp_nonce }}"`; inline handlers (onclick=, onsubmit=…)
  never run — use app.js's data attributes (`data-confirm`, `data-require`, `data-busy`, `data-autosubmit`,
  `data-filter`, `data-nav`) or a listener in app.js. Never put template values into JS code in an attribute.
  The service worker marks a saved copy with `<meta name="tl-saved">` (not a script) and keeps the cached CSP
  header, whose nonce matches the saved page. `test_templates_have_no_inline_handlers_and_nonce_every_script` guards it.
- Requests (2026-12-02, second security round): messages after an action go through the session (`_flash(request,
  url, msg)` → `render()` shows it once as `msg`), never `?msg=`/`?error=` in the URL — a link could put its own words
  on our page; /login shows only codes from `LOGIN_ERRORS`. JSON APIs check the login first, then read the body with
  `_json_body` (not an object → 400); `_int()` and `BadRequest` turn bad numbers into 400, too-big ids give 404.
  `BodyLimit` refuses bodies over `MAX_BODY` (1 MB) before anything reads them (413, chunked ones too).
  `titles.parse_title` reads only the first `MAX_TITLE` (300) chars — the old parser was quadratic on «((((…».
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
user deleted is not re-added; planned (unmarked) lessons = blue italic — or left out when the teacher unticks
«Записувати й заплановані» on /sheet (asked 2026-12-07; `users.sheet_planned`, remembered for the automatic runs,
shown in the update log): cells we wrote for them are cleared as ours, manual ones stay, «план» still counts the month.

## Tests
`tutorledger/fake_google.py` is the in-memory Sheets/Calendar fake the tests and the demo share. GitHub runs the tests
inside the `build` job before the image is built (2026-12-16), so a failed test blocks the merge. Keep them in that job:
a separate job that `build` needs would leave `build` skipped, which GitHub counts as passed. Real example sheet
(contains children's personal data!) must never be committed — only test against it locally from a scratch copy. Never
copy names from it into tests/demo.

## Server and deploy
- The `docker compose` stack `journal` runs on the server from an HTTPS clone of this repo (DEPLOY.md). Update: the PR is
  merged, the `image` workflow on `main` is green, then on the server `cd ~/journal && sh deploy/update.sh`.
  The script writes `data/notice.txt` (banner on every page via `render`), pulls, recreates the app, waits for
  /healthz, then the scheduler, removes the notice. While the app is down Funnel answers 502: the service worker
  serves the saved page marked `window.TL_SAVED`, app.js shows "журнал оновлюється", queues marks on 502–504 (and
  never drops queued marks on 5xx), polls /healthz every 15 s and reloads. Don't build the image on
  the server: it took 20–40 min on the old disk.
- app and tailscale have separate networks (2026-12-22), so either can restart alone. With `network_mode:
  service:tailscale` a restart of tailscale left the app in a dead netns (502 until it was recreated), and on boot the
  app never came up if dockerd started it first. Don't go back to it (`tests/test_deploy.py`).
  `deploy/journal-up.service` (installed on the server, see DEPLOY.md) runs `docker compose up -d --no-build` after
  docker.service: a second try for whatever did not start.
- Night power-off (owner's request 2026-12-06, to save power): `deploy/night-off.timer` at 01:00 Kyiv runs
  `night-off.service` — RTC alarm for WAKE (07:00) via `rtcwake -m no -u`, then `systemctl poweroff`; the timer
  is not Persistent (a server switched on by hand at night stays on). `NIGHT_OFF=01:00-07:00` in `.env` →
  `<body data-night>` → app.js says «вимкнено на ніч, увімкнеться о 07:00» instead of «йде оновлення»; marks
  queue in the phone as during an update. A power cut while off boots the server at once (AFTERG3, CLAUDE.local.md).

## Google
- The OAuth app must be published "In production" (Testing mode kills refresh tokens after 7 days).
- Quotas (measured 2026-12-08): one sheet update ≈ 9 Sheets reads + 2 writes (+ up to ~4 more when a tab
  or rows are created), the calendar is read on opening the schedule at most every 10 min per tutor. Limits:
  Sheets 60/min per user and 300/min per project (reads and writes each), Calendar 600/min per user, no daily cap.
  `GoogleClient.request` retries 429 after 2 and 4 s — lengthen it if teachers ever hit the per-minute limit.

## Pay model (decided with the user 2026-11-28)
- `users.rate_ind/rate_grp` = what the TEACHER earns per hour per child (250/150 default); set by admin per
  teacher. `users.share_pct` = school share (default 50%, per teacher). Parent price =
  rate / (1 − share), rounded to whole UAH. `titles.price` = per-student teacher-pay override (admin only).
- Parents pay the school, the school pays teachers. Payouts: `payouts` table; status per month in `stats.py`.
- Rate history (`rates.py`, table `rates`, decided 2026-12-08): a change in the admin form applies from the 1st of
  the current Kyiv month (whole month, earlier months keep theirs; a second change that month replaces it).
  Rows: month 'YYYY-MM' + base '' (rates before the first change, written on the first change). `users.rate_*`/
  `share_pct` stay the current values; `load_lessons` gives each lesson its month's rate and share. The sheet
  export writes the month's rates into the four numbers after «Оплата заняття» (number → number only; formulas,
  text, empty stay) and reports «Ставку в таблиці змінено». `titles.price` has no history.
- In a group lesson no child counts longer than the event lasts (fixed 2026-12-01: a group title ending in
  "(2 години)" stored 2 h on the last child, so a 1.5 h group of three showed 750 instead of 675). Brackets on a child
  in a group title ("Аня, Петро (1год)") still mean that child's hours — teachers use them that way.
- One child came to a group lesson (decided 2026-12-14, «усе як інд.»): marked done, exactly one present and nobody
  else paid (`Lesson.alone`) → individual for that child: the month's individual rate (unless `titles.price`), the
  individual parent price, the «Індив» day column, «інд. (з групи «…»)» on /month, chip «як інд.» on the card, a hint
  in the mark form. Another child cancelled late (paid) → stays a pair; nobody present → not alone. `is_group` stays
  what was scheduled (card members, attendance box, the «план» columns); pay/sheet/grid read `paid_as_group`.
- Late cancellation by student OR parents is paid in full (whole lesson); by the teacher — not paid.
  In groups a child can be "absent, cancelled late" (`absences.late`) → that child is paid.
  Late-paid lessons go into the sheet as normal (non-italic) day hours.
- Payout details (IBAN/card) are admin-only, stored encrypted (`crypto.py`, key = SECRET_KEY), masked in UI.
  IBAN, card and tax id (`stats.SECRET_DETAILS`) are never rendered back into the form: their fields stay empty
  with a masked placeholder, empty = keep the saved value, «Стерти реквізити» (`details_clear`) removes all.

## Lessons without the calendar (lessons.py, decided with the owner 2026-12-06)
Events have `source`: calendar | manual | moved. «+ Урок» (schedule; teacher in own journal, admin in any — the form's
«Журнал вчителя» select switches via /admin/view and reopens with ?add=1): date, time, minutes, own children
(checkboxes behind one field «Виберіть дітей» that opens the list — `data-al-toggle`, asked 2026-12-14) + new names, optionally weekly until a date (`series`, max 26). Children are named in the title
(`lessons.title_for`: «А, Б та В»), so pay/sheet/stats need nothing new. «+ Учень» on /students creates a child +
title without lessons. Admin only: hand one unmarked lesson to another teacher (copy `mv:<uid>:<event>` with
`origin_*`, original `removed=2`; sync keeps 2, copies follow the calendar's time, die with the original) and back;
hand a child over from a date (`transfers`: solo lessons move now and after every sync, group lessons stay and are
counted; the new teacher's child is linked to the same school student; history stays; `attention` skips it).
Marked lessons are never moved or deleted.
«Перенести на інший час» (2026-12-16; under the mark form, only manual unmarked lessons): one lesson or also the later
ones of its series (`lessons.reschedule`: the same shift in days, the new wall-clock time, marked ones stay). Overlaps
with the teacher's own lessons (`lessons.clashes`; cancelled ones take no time, back to back is fine) are only a warning,
never a refusal: live under the fields of both forms (`data-clash` → `/api/lessons/clash`) and in the message after saving.
Sync's `existing` reads only source='calendar'. `/api/mark` refuses hidden lessons (removed 1/2 → 409; stale pages,
offline queues). Giving one lesson back while its child is handed over is refused (it would bounce at the next sync);
handing the child back stops the transfer the other way and returns its unmarked lessons from that date.

## Teacher features
Tabs (step 3 of the design review, 2026-12-09): Розклад · Учні · Оплата (/month, was «Місяць») · Адмін (admins
only, /admin) · Ще. «Ще» is a link to /settings with `data-dialog="more-menu"`: app.js opens the menu dialog in
base.html (Таблиця, Налаштування, Пристрої; the privacy page is only linked from /login — the owner's call) instead; the tab is lit on /sheet, /settings, /sessions.
Schedule: the «Сьогодні» block on top lists the whole day whatever week/month is shown below (asked 2026-12-03:
finding today by scrolling at the end of a month was hard); the next lesson has «Минулого разу» open. It shows on
every screen: the day list is one column at any width, and hiding it above 760 px left tablets without it (2026-12-05).
Today's cards are on the page twice, so JS that changes a card must use querySelectorAll.
Week and month are short rows (`.days.compact`, compact week decided 2026-12-09): a closed row is the name (a done
lesson gets a tick) with the format/subject chips on a line under it (the owner's choice: those chips vary per lesson),
a tap opens the full card; past unmarked lessons render open (`overdue expanded`).
Free windows of ≥30 min between a day's lessons show as dashed strips (`ledger.free_windows`, `WINDOW_MIN`; cancelled
lessons take no time) — asked by the owner. Lessons that overlap get an amber strip in the same place
(`ledger.overlaps`, the owner's choice 2026-12-26): «Накладка 30 хв», or «Схоже на дубль» when one child is in both. It
is only a hint: pay and the sheet count both lessons; cancelled lessons and lessons back to back are no overlap. The (i)
by the tap hint explains the stripe (the title's color, set on «Учні»). Mark form: note, subject, format and trial fold
under «Більше» (`#mark-more`; JS opens it when any is set). The child page shows the school student number as «ID: N» —
«Учень школи № N» read like school number N.
Child page: next 3 lessons apart, history filtered by month (`?p=YYYY-MM`, `stats.child_summary` totals), last 5 +
«Показати ще». «Учні» (/students, step 4 of the design review, 2026-12-09) is a list of the teacher's children with a non-hidden
title — each child of a group on its own row: search (`data-filter`, `data-key` = name + ПІБ), filters «Усі · Пробні ·
Без ПІБ» (`?f=`), next lesson or the last one, «Зв'язатися», «+ Учень»; sorted in the Ukrainian alphabet (`_uk_key`).
The calendar names (color, members, price, merge, hide) and ПІБ/class for the sheet moved to /students/titles
(the old page); there «Додати дитину» opens a picker of existing children (JSON `#children-data` once per
page, `initChildPicker`; Safari barely shows <datalist>).
Row actions on «Учні» (asked 2026-12-10, merging was hard to find): swipe a row left on a touch screen (Telegram-like),
«⋯» menu with a mouse (`(hover: hover) and (pointer: fine)`), and the card «Дії з учнем» on the child page — «Об'єднати
з…» (picker dialog, similar names first, the chosen child's name stays), «Приховати: не учень», «Видалити». Nothing is
erased (calendar children come back with every sync anyway): `children.archived` (date) + `archived_kind` deleted|hidden
move the child to the 4th filter «Архів» with «Повернути» (`app._archive_child`, `/api/child` `archive`/`restore`).
Deleted = off the list only, its lessons stay in the schedule, pay and the sheet; hidden = also `_hide_non_lesson` on its
titles (out of schedule, pay, sheet) and refused with 409 when the child has conducted lessons (pay must never change
from a swipe — the dialog offers «Видалити» or «Об'єднати» instead). Restore unhides those titles. `attention` skips
archived children. One menu and two dialogs per page (`_macros.kid_dialogs`, `#kids-data`), `initKids` in app.js.
Prep card ("Минулого разу": previous done lesson's topic/HW/next plan + per-child reports, `attach_previous`),
per-child reports in group lessons (table `child_reports`, textarea under each child in the mark form; shown on the
card, the child page and "Минулого разу"; `save_mark(child_reports=None)` leaves them as they are), fields homework /
next_plan, lesson format online/offline (mark > title default > calendar meet link > location), meeting and
board links (calendar hangoutLink/conferenceData/description; per-title fallback), trial profile on child page
with status regular/trial/declined, PWA (manifest, icons, `/sw.js`) and offline queue for marks (app.js,
localStorage). The desktop app's browser pane cannot register service workers — verify SW in real Chrome.
