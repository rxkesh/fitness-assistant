#!/usr/bin/env bash
# Run the fitness backend as systemd user services that start at boot.
#
#   scripts/service.sh install    render the units into ~/.config/systemd/user, enable, start
#   scripts/service.sh status     both units, and whether the API answers
#   scripts/service.sh logs       follow the API's log (journalctl)
#   scripts/service.sh restart    restart the API (after `git pull`; migrate first if needed)
#   scripts/service.sh uninstall  stop, disable and remove both units
#
# User services start at boot only with lingering on (`loginctl show-user $USER -p
# Linger`); install checks it. No root is needed. See docs/operations.md.
set -euo pipefail
cd "$(dirname "$0")/.."
REPO="$(pwd)"
UNITS="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
NAMES=(fitness-db.service fitness-api.service)

die() { echo "service.sh: $1" >&2; exit 1; }

case "${1:-}" in
  install)
    UV="$(command -v uv)" || die "uv is not on PATH"
    [ -x .dev/pg/bin/postgres ] || die "no PostgreSQL in .dev/pg: run make setup first"
    [ -d .dev/pgdata ] || die "no database in .dev/pgdata: run make db once first"
    [ "$(loginctl show-user "$USER" -p Linger --value 2>/dev/null)" = yes ] ||
      echo "warning: lingering is off, so these start at login, not at boot" \
        "(turning it on needs: sudo loginctl enable-linger $USER)" >&2
    if ! systemctl --user is-active -q fitness-db.service &&
        .dev/pg/bin/pg_ctl -D .dev/pgdata status >/dev/null 2>&1; then
      die "a database started by hand is running; stop it first: make db-stop"
    fi
    if ! systemctl --user is-active -q fitness-api.service &&
        { exec 3<>/dev/tcp/127.0.0.1/8000; } 2>/dev/null; then
      exec 3>&-
      die "something already listens on port 8000 (a make run or run-lan?); stop it first"
    fi
    mkdir -p "$UNITS"
    for unit in "${NAMES[@]}"; do
      sed -e "s|@REPO@|$REPO|g" -e "s|@UV@|$UV|g" "deploy/systemd/$unit" > "$UNITS/$unit"
    done
    systemctl --user daemon-reload
    systemctl --user enable --now "${NAMES[@]}"
    echo "installed and started; check with: scripts/service.sh status"
    ;;
  status)
    systemctl --user --no-pager status "${NAMES[@]}" | grep -E "^●|Active:|Main PID:" || true
    # R2P mode serves only on its unix socket; otherwise ask where the scripts reach it.
    sock=$(uv run --no-sync python -c 'from fitness.config import get_settings as g
s = g(); print(s.socket_path if s.auth_mode == "r2p" and s.socket_path else "")')
    if [ -n "$sock" ]; then
      check=(curl -s --max-time 3 --unix-socket "$sock" http://fitness/healthz)
    else
      check=(curl -sk --max-time 3 "$(uv run --no-sync python -c \
        'from fitness.config import default_api_url; print(default_api_url())')/healthz")
    fi
    if "${check[@]}"; then
      echo
    else
      echo "the API is not answering"
    fi
    ;;
  logs)
    journalctl --user -u fitness-api.service -f
    ;;
  restart)
    systemctl --user restart fitness-api.service
    ;;
  uninstall)
    systemctl --user disable --now "${NAMES[@]}" 2>/dev/null || true
    for unit in "${NAMES[@]}"; do rm -f "$UNITS/$unit"; done
    systemctl --user daemon-reload
    echo "removed; the data in .dev/pgdata is untouched"
    ;;
  *)
    sed -n '2,12p' "$0" | sed 's/^# \{0,1\}//' >&2
    exit 2
    ;;
esac
