#!/usr/bin/env bash
set -euo pipefail

project=autopodcast-dev
private=$PWD/.postgres-dev
if [[ $1 == test-compose ]]; then
    private=$(mktemp -d /tmp/autopodcast-db-XXXXXXXX)
    project=autopodcast-test-${private##*-}
    project=${project,,}
fi
export DEV_SOCKET_DIR=$private/socket
compose=(docker --context default compose --env-file /dev/null -f infrastructure/compose.yml -p "$project")

start() {
    # Only the checkout owner can traverse the parent. The container UID differs.
    if [[ $DEV_SOCKET_DIR == *,* || $(printf %s "$DEV_SOCKET_DIR" | wc -c) -gt 93 ]]; then
        echo "Use a shorter checkout path without commas for the PostgreSQL socket" >&2
        exit 1
    fi
    mkdir -m 700 -p "$private"
    [[ ! -L $private && -O $private && $(stat -c %a "$private") == 700 ]]
    if [[ ! -d $DEV_SOCKET_DIR ]]; then
        mkdir -m 1777 "$DEV_SOCKET_DIR"
    fi
    [[ ! -L $DEV_SOCKET_DIR ]]
    "${compose[@]}" up -d --wait --wait-timeout 60
    uv run --locked --offline --group services python apps/backend/migrations/dev_upgrade.py
}

sql() {
    "${compose[@]}" exec -T postgres psql -XAt -v ON_ERROR_STOP=1 -h /socket \
        -U autopodcast_dev -d autopodcast_dev -c "$1"
}

case $1 in
    db-up) start ;;
    db-down) "${compose[@]}" down ;;
    db-shell) "${compose[@]}" exec postgres psql -h /socket -U autopodcast_dev -d autopodcast_dev ;;
    test-compose)
        trap '"${compose[@]}" down -v || exit 1; rmdir "$DEV_SOCKET_DIR" "$private"' EXIT
        start
        [[ $(sql "SELECT current_setting('listen_addresses') = ''") == t ]]
        sql 'INSERT INTO episodes(owner_id, episode_id) VALUES (gen_random_uuid(), gen_random_uuid())'
        "${compose[@]}" down
        PGHOSTADDR=127.0.0.1 PGPORT=1 start
        [[ $(sql 'SELECT count(*) FROM episodes') == 1 ]]
        [[ $(sql 'SELECT version_num FROM alembic_version') == 0002_publications ]]
        ;;
    *) exit 2 ;;
esac
