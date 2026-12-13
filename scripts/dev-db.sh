#!/usr/bin/env bash
# Project-local PostgreSQL for development and tests (no Docker, no root).
# Binaries: .dev/pg (conda-forge)   Data: .dev/pgdata   Port: 54329, loopback only.
set -euo pipefail
cd "$(dirname "$0")/.."

PG=.dev/pg/bin
DATA=.dev/pgdata
PORT=54329

case "${1:-}" in
  install)
    [ -x "$PG/postgres" ] || mamba create -y -q -p .dev/pg -c conda-forge postgresql=17
    ;;
  start)
    if [ ! -d "$DATA" ]; then
      "$PG/initdb" -D "$DATA" -U fitness --auth=trust -E UTF8 >/dev/null
    fi
    if ! "$PG/pg_ctl" -D "$DATA" status >/dev/null 2>&1; then
      "$PG/pg_ctl" -D "$DATA" -l .dev/pg.log -w \
        -o "-p $PORT -c listen_addresses=127.0.0.1 -c unix_socket_directories=''" start >/dev/null
    fi
    for db in fitness fitness_test fitness_eval; do
      "$PG/psql" -h 127.0.0.1 -p $PORT -U fitness -d postgres -tAc \
        "SELECT 1 FROM pg_database WHERE datname='$db'" | grep -q 1 ||
        "$PG/createdb" -h 127.0.0.1 -p $PORT -U fitness "$db"
    done
    echo "postgres ready on 127.0.0.1:$PORT"
    ;;
  stop)
    "$PG/pg_ctl" -D "$DATA" stop -m fast
    ;;
  *)
    echo "usage: $0 install|start|stop" >&2
    exit 2
    ;;
esac
