#!/usr/bin/env bash
# Встановлення на Debian. Запускати від root з теки репозиторію: sudo bash deploy/install.sh
set -euo pipefail
APP=/opt/tutorledger
SRC="$(cd "$(dirname "$0")/.." && pwd)"

id tutorledger >/dev/null 2>&1 || useradd --system --home "$APP" --shell /usr/sbin/nologin tutorledger
mkdir -p "$APP/data"
rsync -a --delete --exclude .venv --exclude data --exclude .env --exclude .git "$SRC/" "$APP/"
if ! command -v uv >/dev/null 2>&1; then
  curl -LsSf https://astral.sh/uv/install.sh | env UV_INSTALL_DIR=/usr/local/bin sh
fi
cd "$APP"
UV_PYTHON_INSTALL_DIR=/opt/tutorledger/.python uv sync --no-dev --frozen 2>/dev/null || UV_PYTHON_INSTALL_DIR=/opt/tutorledger/.python uv sync --no-dev
[ -f "$APP/.env" ] || { cp "$APP/.env.example" "$APP/.env"; echo ">> Заповніть $APP/.env і запустіть скрипт ще раз"; }
sed -i "s#^DATA_DIR=.*#DATA_DIR=$APP/data#" "$APP/.env"
chown -R tutorledger:tutorledger "$APP"
chmod 600 "$APP/.env"
install -m 644 "$APP/deploy/tutorledger.service" "$APP/deploy/tutorledger-cron.service" "$APP/deploy/tutorledger-cron.timer" /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now tutorledger.service tutorledger-cron.timer
systemctl restart tutorledger.service
systemctl --no-pager status tutorledger.service | head -5
