---
name: deploy
description: Update the journal on the server after changes are merged to main — check the GitHub image build, run deploy/update.sh over SSH, verify the new image is live. Use when the user asks to deploy, update or "перевести/оновити сервер".
---

# Deploy the journal to the server

The server ran from a slow USB 2.0 flash drive until 2026-12-06 (now a SATA SSD); there recreating containers
cost minutes of downtime (502 from Tailscale Funnel). Even on the SSD the journal is down while the app container
is recreated. Treat every deploy as user-visible.

## Before

1. **Explicit OK from the user for this deploy, now.** CLAUDE.md: never start/restart services without it. An OK
   for an earlier deploy does not carry over. Ask about timing — teachers mark lessons in the evening; late
   evening or a weekday morning is quiet.
2. Host, user and folder are in the gitignored `CLAUDE.local.md`. Never write them into tracked files.
3. The commit is on `origin/main` and the `image` workflow for it is green:
   ```bash
   gh run list --workflow image.yml --branch main --limit 3
   gh run view <id> --log | grep -o "pushing manifest for ghcr.io/skr1li/tutorledger:latest@sha256:[0-9a-f]*"
   ```
   Note the digest — it is what must end up running.
4. Optional, read-only: IO pressure on the server (`cat /proc/pressure/io`). If avg10 is above ~60%, wait.

## Deploy

Run it in the background (it took 15–25 min on the flash; expect much less on the SSD) and keep the output:
```bash
ssh -o ServerAliveInterval=30 <user>@<host> 'cd ~/journal && git pull --ff-only && sh deploy/update.sh'
```
`deploy/update.sh` shows the «Йде оновлення» notice on every page, pulls the image, recreates `app`, waits for
/healthz, then recreates `scheduler` and removes the notice. Do not poll the output file; wait for the
background task to finish.

Never touch other compose projects on the box (see CLAUDE.local.md). The `tailscale` container is recreated only when
its block in docker-compose.yml changed; the public address is gone for those seconds. The app does not depend on it
any more (separate networks since 2026-12-22), but restarting it by hand still needs the user's OK.

## Verify

```bash
ssh <user>@<host> 'for c in journal-app journal-scheduler; do docker inspect -f "{{.Image}} {{.State.Status}} {{.State.StartedAt}}" $c; done;
  docker image inspect -f "{{index .RepoDigests 0}}" ghcr.io/skr1li/tutorledger:latest;
  docker logs --since 20m journal-app 2>&1 | grep -ciE "error|traceback";
  docker exec journal-app python -c "import urllib.request;print(urllib.request.urlopen(\"http://127.0.0.1:8000/healthz\").read())"'
curl -s -o /dev/null -w "%{http_code} %{time_total}s\n" https://<funnel-address>/   # 303 = up, redirect to login
```
The RepoDigest must match the digest from the workflow log. For a fix the user reported, also check the case
itself read-only (see the `server-status` skill for DB queries).

## After

Tell the user the timeline (pull, app down from–to, done), what was verified and what was not. If timings
differ a lot from the notes in CLAUDE.local.md, update them there.

Rollback: put `JOURNAL_IMAGE=ghcr.io/skr1li/tutorledger:sha-<short>` into the server's `.env` and run
`docker compose pull app && docker compose up -d --no-build app` (with the user's OK); remove the line to return
to `latest`.
