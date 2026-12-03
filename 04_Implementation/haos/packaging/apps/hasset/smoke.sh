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

# Demonstrate the same SQLite stage/category on an App-owned file whose owner
# write bit is missing. The fixture is separate from the ordinary migration.
probe_marker="$(seed_schema1 "$probe_volume")"
probe_file() {
    docker run --rm --mount "type=volume,source=$probe_volume,target=/data" \
        --entrypoint python hasset-schema1-check -c "$1"
}
probe_file 'import os; p="/data/hasset/hasset.sqlite3"; assert os.stat(p).st_uid == 10001; os.chmod(p, 0o400)'
probe_fingerprint='import hashlib; from pathlib import Path; print(hashlib.file_digest(Path("/data/hasset/hasset.sqlite3").open("rb"), "sha256").hexdigest())'
probe_sha="$(probe_file "$probe_fingerprint")"
start_app hasset-failed-check "$probe_volume"
test "$(timeout 45 docker wait "$container")" = 1
docker logs "$container" 2>&1 | grep -Fx \
    'HAsset startup stopped: SQLite failure during schema 2 creation (SQLITE_READONLY)'
test "$(probe_file "$probe_fingerprint")" = "$probe_sha"
docker rm "$container"

start_app hasset-check "$probe_volume"
test "$(check_ingress 172.30.32.2 hasset-check allowed 2)" = "$probe_marker"
probe_file 'import os, stat; s=os.stat("/data/hasset/hasset.sqlite3"); assert (s.st_uid,s.st_gid,stat.S_IMODE(s.st_mode)) == (10001,10001,0o600)'
docker stop -t 45 "$container"
check_logs
docker rm "$container"
echo "Corrected App migrated the same owner-read-only fixture with private mode and marker preserved"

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
