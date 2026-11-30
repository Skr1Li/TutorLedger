#!/bin/sh
# The journal-backup container: every 6 hours uploads the nightly database copies (data/backups) to Google Drive
# and removes copies older than KEEP_DAYS days there. rclone only sees files it created itself (drive.file scope).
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
