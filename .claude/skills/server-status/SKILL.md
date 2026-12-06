---
name: server-status
description: Read-only health check of the journal server and read-only questions about its live data (which image runs, is it up, disk pressure, recent errors, sessions, a particular lesson's numbers). Use when the user asks "що там на сервері", "журнал працює?", or to confirm a bug against real data.
---

# Journal server: status and live data (read-only)

Host and user: gitignored `CLAUDE.local.md`. Everything here only reads. Restarting, recreating, pulling,
deleting images or writing to the database needs the user's explicit OK (see the `deploy` skill).

## Status in one SSH call

```bash
ssh -o ConnectTimeout=10 <user>@<host> 'date +%H:%M:%S; head -1 /proc/pressure/io;
  cd ~/journal && git log --oneline -1;
  docker compose ps --format "{{.Name}}\t{{.Status}}\t{{.Image}}";
  for c in journal-app journal-scheduler; do echo "$c $(docker inspect -f "{{.Image}} started {{.State.StartedAt}}" $c)"; done;
  echo "latest $(docker image inspect -f "{{.Id}} {{index .RepoDigests 0}}" ghcr.io/skr1li/tutorledger:latest)";
  docker logs --since 1h journal-app 2>&1 | grep -iE "error|traceback|busy|login|session" | tail -20;
  docker exec journal-app python -c "import urllib.request;print(urllib.request.urlopen(\"http://127.0.0.1:8000/healthz\",timeout=5).read().decode())"'
```

How to read it:
- `some avg10` in /proc/pressure/io: the disk is busy. On the SSD (since 2026-12-06) it stays near 0; a long
  stretch above ~30% means something heavy runs (on the old flash drive 60–90% was normal and pages got slow).
- App image Id equal to `latest` Id = the newest pulled image runs. A different Id = pulled but not recreated.
- Container logs start at the last recreate; older logs are gone. Since 2026-12-06 the app log has a line per
  request (`tutorledger.access`: IP, method, path without query, status, ms) — the IPs are personal data: quote
  counts or a single line the user asks about, never dump them.
- No `tutorledger.sqlite3-wal` in `~/journal/data` while the app runs means the WAL keeper is missing
  (every request checkpoints — slow); see `db.keep_wal`.

## Questions about live data

Run Python inside the app container against a **read-only** connection; send the script on stdin:
```bash
ssh <user>@<host> 'docker exec -i journal-app python -' < script.py
```
```python
import sqlite3
from datetime import date
from tutorledger.ledger import load_lessons
c = sqlite3.connect("file:/data/tutorledger.sqlite3?mode=ro", uri=True)
c.row_factory = sqlite3.Row
user = c.execute("SELECT * FROM users WHERE id=?", (2,)).fetchone()
for l in load_lessons(c, user, date(2026, 12, 1), date(2026, 12, 2)):
    print(l.start, l.status, [m.hours for m in l.members], l.amount)
```
The container runs the deployed code, not the working tree: to compare old and new rules, reimplement the new
rule in the script.

Privacy: the data holds children's names and parents' phones. Print only what the question needs (ids,
counts, hours, sums), never paste it into tracked files, tests, commit messages or PR text — tests and demo
use fictional names (see the `privacy-check` skill).
