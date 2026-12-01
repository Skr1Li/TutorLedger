---
name: privacy-check
description: Before committing or pushing to this PUBLIC repo, scan the staged diff and the commit message for real children's names, emails, the server address and tailnet name. Use before every commit, push or PR in TutorLedger, and whenever real data was looked at in the session.
---

# Privacy check before commit / push

The repository is public (portfolio). Real children's names, parents' data, teachers' emails, the server's
address, SSH user and tailnet name must never land in it — not in code, tests, demo seed, docs, commit messages
or PR descriptions. Tests and the demo use fictional names only.

## 1. Build the list of private terms (in memory only)

- Host, SSH user, tailnet/Funnel name, other projects on the box: from the gitignored `CLAUDE.local.md`.
- Real names and emails from the live database, read-only (see `server-status`):
  ```python
  import sqlite3
  c = sqlite3.connect("file:/data/tutorledger.sqlite3?mode=ro", uri=True)
  for (n, f) in c.execute("SELECT name, full_name FROM children"): print(n); print(f)
  for (e,) in c.execute("SELECT email FROM users"): print(e)
  ```
  Keep the output in the conversation only. Never write it to a file inside the repo.

A name that already appears somewhere in the repo is not a reason to add it again; a whole real event title or
a full name is never fine.

## 2. Scan

```bash
git diff --cached | grep "^+" | grep -inE "<term1>|<term2>|…"
git log origin/main..HEAD --format=%B | grep -inE "<term1>|<term2>|…"
```
Also look for: `@gmail.com` and other real addresses (test addresses are `@example.com`), IP addresses,
`.ts.net`, the SSH user name, screenshots or files copied from the real sheet ("Облік уроків").

## 3. If something matches

- In the working tree: replace with a fictional name (keep the test's meaning: same number of children, same
  hours), rerun tests.
- Already committed but not pushed: rewrite those commits (e.g. rebuild them with `git commit-tree` from fixed
  trees, or `git reset --soft` and recommit) so the term is in no commit of the branch, not just the last one.
- Already pushed: stop and tell the user — removing it from GitHub history is their call.
