#!/bin/sh
# Контейнер journal-backup: кожні 6 годин відправляє нічні копії бази (data/backups) на Google Диск
# і прибирає там копії, старші за KEEP_DAYS днів. rclone бачить лише файли, які сам створив (scope drive.file).
set -u
FILES="tutorledger-*.sqlite3"
while true; do
  if [ -s "$RCLONE_CONFIG" ]; then
    if rclone copy /backups "$REMOTE" --include "$FILES" --log-level NOTICE \
       && rclone delete "$REMOTE" --include "$FILES" --min-age "${KEEP_DAYS}d" --log-level NOTICE; then
      echo "$(date '+%F %T') копії на Google Диску оновлено"
    else
      echo "$(date '+%F %T') не вдалося відправити копії, спробую через 6 год"
    fi
  else
    echo "rclone ще не налаштовано ($RCLONE_CONFIG) — див. DEPLOY.md"
  fi
  sleep 21600
done
