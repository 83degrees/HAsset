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

start_app
marker="$(check_ingress 172.30.32.2 allowed)"
test -n "$marker"
check_ingress 172.30.32.4 rejected
docker restart -t 45 "$container"
observed="$(check_ingress 172.30.32.2 allowed)"
test "$observed" = "$marker"
docker stop -t 45 "$container"
check_logs
docker rm "$container"
start_app
observed="$(check_ingress 172.30.32.2 allowed)"
test "$observed" = "$marker"
check_logs
echo "Protected diagnostics returned the same database initialization marker after restart and container replacement"
