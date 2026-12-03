#!/usr/bin/env bash
set -euo pipefail

checks="$1"
container=hasset-app-check
network=hasset-ingress-check
volume=hasset-data-check
probe_volume=hasset-migration-probe

cleanup() {
    docker logs "$container" || true
    docker rm -f "$container" || true
    docker volume rm "$volume" "$probe_volume" || true
    docker network rm "$network" || true
}
trap cleanup EXIT

docker network create --subnet 172.30.32.0/24 "$network"
docker volume create "$volume"
docker volume create "$probe_volume"

start_app() {
    local image="$1" data_volume="$2"
    docker run --detach --init --network "$network" --ip 172.30.32.3 \
        --mount "type=volume,source=$data_volume,target=/data" \
        --name "$container" "$image"
}

check_ingress() {
    local address="$1"
    local image="$2"
    shift 2
    docker run --rm --network "$network" --ip "$address" \
        --mount "type=bind,source=$checks,target=/checks,readonly" \
        --entrypoint python "$image" /checks/check_http.py "$@"
}

check_logs() {
    local logs
    logs="$(docker logs "$container" 2>&1)"
    if grep -Fq '[ERROR]' <<< "$logs"; then
        echo 'App reported an error during startup or shutdown' >&2
        exit 1
    fi
}

seed_schema1() {
    local data_volume="$1" marker
    start_app hasset-schema1-check "$data_volume" >&2
    marker="$(check_ingress 172.30.32.2 hasset-schema1-check allowed 1)"
    test -n "$marker"
    docker stop -t 45 "$container" >&2
    check_logs
    docker rm "$container" >&2
    printf '%s\n' "$marker"
}

# Compare the exact failed image on a separate synthetic volume. The probe
# records whether the live failure reproduces without making it a CI pass criterion.
probe_marker="$(seed_schema1 "$probe_volume")"
start_app hasset-failed-check "$probe_volume"
if observed="$(check_ingress 172.30.32.2 hasset-failed-check allowed 2)" && test "$observed" = "$probe_marker"; then
    echo 'Failed Beta image migrated the synthetic schema 1 volume successfully'
else
    echo 'Failed Beta image did not preserve the synthetic marker and expected schema'
    docker logs "$container"
fi
docker stop -t 45 "$container"
docker rm "$container"

marker="$(seed_schema1 "$volume")"
start_app hasset-check "$volume"
observed="$(check_ingress 172.30.32.2 hasset-check allowed 2)"
test "$observed" = "$marker"
check_ingress 172.30.32.4 hasset-check rejected
docker restart -t 45 "$container"
observed="$(check_ingress 172.30.32.2 hasset-check allowed 2)"
test "$observed" = "$marker"
docker stop -t 45 "$container"
check_logs
docker rm "$container"
start_app hasset-check "$volume"
observed="$(check_ingress 172.30.32.2 hasset-check allowed 2)"
test "$observed" = "$marker"
check_logs
echo "Protected diagnostics returned the original schema 1 marker after migration, restart and container replacement"
