#!/bin/sh
# Updates the journal on the server: new code from GitHub and the image built by GitHub Actions.
# Usage (on the server): cd ~/journal && sh deploy/update.sh
#
# For the whole update every page shows a notice (data/notice.txt), so the teachers know why the journal is slow
# or not answering. The app container is recreated first and the scheduler only after the journal answers again:
# recreating both at once makes them compete for the slow flash drive and the journal stays down longer.
set -eu
cd "$(dirname "$0")/.."

notice=data/notice.txt
printf '%s\n' "Йде оновлення журналу. Кілька хвилин сторінки можуть відкриватися повільно або не відкриватися зовсім — позначки уроків не загубляться." > "$notice"
trap 'rm -f "$notice"' EXIT

echo "$(date +%H:%M:%S) код з GitHub"
git pull --ff-only
echo "$(date +%H:%M:%S) новий образ"
docker compose pull app
echo "$(date +%H:%M:%S) перезапуск журналу"
docker compose up -d --no-build app

echo "$(date +%H:%M:%S) чекаю, поки журнал відповість…"
tries=0
until docker exec journal-app python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=5)" >/dev/null 2>&1; do
  tries=$((tries + 1))
  if [ "$tries" -gt 120 ]; then
    echo "Журнал не відповідає 20 хв — дивіться: docker compose logs app" >&2
    exit 1
  fi
  sleep 10
done

echo "$(date +%H:%M:%S) журнал працює, перезапуск планувальника"
docker compose up -d --no-build scheduler
echo "$(date +%H:%M:%S) готово"
