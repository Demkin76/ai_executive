#!/usr/bin/env bash
# Isolated user-owned installation. Run from the uploaded release directory.
set -euo pipefail
umask 077
APP_ROOT="$(pwd -P)"
[[ "$APP_ROOT" =~ ^/[a-zA-Z0-9_/-]+$ ]] || { echo 'Use an absolute installation path without spaces.'; exit 1; }
PG_BIN=/usr/lib/postgresql/16/bin
for binary in "$PG_BIN/initdb" "$PG_BIN/postgres" /usr/sbin/nginx; do test -x "$binary"; done
mkdir -p runtime logs cache tmp backups units data/private
chmod 700 runtime logs cache tmp backups data/private
export TMPDIR="$APP_ROOT/tmp" PIP_CACHE_DIR="$APP_ROOT/cache"
if [[ ! -x .venv/bin/python ]]; then python3 -m venv .venv; fi
.venv/bin/python -m pip install --disable-pip-version-check -r backend/requirements.lock
.venv/bin/python scripts/setup-native-server.py
if [[ ! -f data/private/postgres/PG_VERSION ]]; then
  "$PG_BIN/initdb" -D "$APP_ROOT/data/private/postgres" -U executive --pwfile="$APP_ROOT/data/private/pg-password" --auth-local=scram-sha-256 --auth-host=scram-sha-256 --encoding=UTF8 --locale=C.UTF-8
fi
systemctl --user link "$APP_ROOT"/units/executive-*.service
systemctl --user daemon-reload
systemctl --user enable --now executive-db.service
.venv/bin/python scripts/setup-native-server.py --database
PYTHONPATH=backend .venv/bin/alembic -c backend/alembic.ini upgrade head
/usr/sbin/nginx -t -p "$APP_ROOT/" -c "$APP_ROOT/runtime/nginx.conf"
systemctl --user enable --now executive-api.service executive-worker.service executive-web.service
systemctl --user is-active executive-db.service executive-api.service executive-worker.service executive-web.service
