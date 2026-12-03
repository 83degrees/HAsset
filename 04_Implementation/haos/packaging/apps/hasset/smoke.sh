#!/usr/bin/env bash
set -euo pipefail

checks="$1"
container=hasset-app-check
network=hasset-ingress-check
volume=hasset-data-check

cleanup() {
    docker logs "$container" || true
    docker rm -f "$container" || true
    docker volume rm "$volume" || true
    docker network rm "$network" || true
}
trap cleanup EXIT

docker network create --subnet 172.30.32.0/24 "$network"
docker volume create "$volume"

start_app() {
    docker run --detach --init --network "$network" --ip 172.30.32.3 \
        --mount "type=volume,source=$volume,target=/data" \
        --name "$container" hasset-check
}

check_ingress() {
    local address="$1"
    local mode="$2"
    docker run --rm --network "$network" --ip "$address" \
        --mount "type=bind,source=$checks,target=/checks,readonly" \
        --entrypoint python hasset-check /checks/check_http.py "$mode"
}

check_logs() {
    local logs
    logs="$(docker logs "$container" 2>&1)"
    if grep -Fq '[ERROR]' <<< "$logs"; then
        echo 'App reported an error during startup or shutdown' >&2
        exit 1
    fi
}

read_marker() {
    docker exec --user 10001:10001 "$container" python -c \
        'import sqlite3; db = sqlite3.connect("file:/data/hasset/hasset.sqlite3?mode=ro", uri=True); print(db.execute("SELECT value FROM app_metadata WHERE key = ?", ("initialized_at",)).fetchone()[0])'
}

start_app
check_ingress 172.30.32.2 allowed
check_ingress 172.30.32.4 rejected
marker="$(read_marker)"
test -n "$marker"
docker restart -t 45 "$container"
check_ingress 172.30.32.2 allowed
test "$(read_marker)" = "$marker"
docker stop -t 45 "$container"
check_logs
docker rm "$container"
start_app
check_ingress 172.30.32.2 allowed
test "$(read_marker)" = "$marker"
check_logs
echo "App restart and container replacement preserved the database initialization marker"
