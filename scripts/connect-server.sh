#!/usr/bin/env bash
set -euo pipefail
: "${EXECUTIVE_SSH_TARGET:?Set EXECUTIVE_SSH_TARGET to your SSH alias or USER@HOST}"
exec ssh -N -o ExitOnForwardFailure=yes -o ServerAliveInterval=30 -o ServerAliveCountMax=3 -L 127.0.0.1:8180:127.0.0.1:8180 "$EXECUTIVE_SSH_TARGET"
