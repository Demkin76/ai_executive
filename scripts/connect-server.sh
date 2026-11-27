#!/usr/bin/env bash
set -euo pipefail
echo "LIVE: http://127.0.0.1:8182 · DEMO: http://127.0.0.1:8180"
echo "Держите это окно открытым; Ctrl+C закрывает туннель."
exec ssh -N -o ExitOnForwardFailure=yes -o ServerAliveInterval=30 -o ServerAliveCountMax=3 -o IdentitiesOnly=yes -i "$HOME/.ssh/executive_ed25519" -L 127.0.0.1:8182:127.0.0.1:18120 -L 127.0.0.1:8180:127.0.0.1:8180 hzneznaju@109.245.66.196
