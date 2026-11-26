#!/usr/bin/env bash
set -euo pipefail
umask 077
cd "$(dirname "$0")/.."
export PGPASSWORD="$(cat data/private/pg-password)"
backup="backups/executive-$(date -u +%Y%m%dT%H%M%SZ).dump"
/usr/lib/postgresql/16/bin/pg_dump -h 127.0.0.1 -p 55432 -U executive -Fc executive > "$backup"
/usr/lib/postgresql/16/bin/pg_restore --list "$backup" >/dev/null
printf '%s\n' "$backup"
