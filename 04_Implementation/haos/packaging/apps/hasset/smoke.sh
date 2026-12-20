#!/usr/bin/env bash
set -euo pipefail

checks="$1"
container=hasset-app-check
network=hasset-ingress-check
volume=hasset-data-check
readable=hasset-restore-0644
private=hasset-restore-0600
populated=hasset-restore-populated
schema2=hasset-schema2-populated
schema3=hasset-schema3-backup
upgrade=hasset-schema3-upgrade
rollback=hasset-schema3-rollback
schema4=hasset-schema4-backup
upgrade4=hasset-schema4-upgrade
rollback4=hasset-schema4-rollback
schema5=hasset-schema5-backup
upgrade5=hasset-schema5-upgrade
rollback5=hasset-schema5-rollback
schema6=hasset-schema6-backup
upgrade6=hasset-schema6-upgrade
rollback6=hasset-schema6-rollback
schema7_volumes=(
    hasset-schema7-backup hasset-schema7-upgrade hasset-schema7-rollback
    hasset-beta-two-backup hasset-beta-two-upgrade hasset-beta-two-rollback
    hasset-schema7-accepted-backup hasset-schema7-accepted-upgrade hasset-schema7-accepted-rollback
)
schema8=hasset-schema8-backup
schema9=hasset-schema9-upgrade
rollback8=hasset-schema8-rollback
receipt_restore=hasset-schema9-receipt-restore
prior9=hasset-schema9-prior
upgrade10=hasset-schema10-upgrade
rollback9=hasset-schema9-rollback
failed10=hasset-schema10-failed
corrected10=hasset-schema10-corrected
accepted10=hasset-schema10-accepted
upgrade11=hasset-schema11-upgrade
rollback10=hasset-schema10-rollback
hot=hasset-restore-hot-journal
fresh=hasset-first-install
staged_backup=hasset-schema11-backup
staged_prepared=hasset-schema11-prepared
staged_recovered=hasset-schema11-recovered
active_compat=hasset-schema12-activated
staged_volumes=("$staged_backup" "$staged_prepared" "$staged_recovered" "$active_compat")

cleanup() {
    docker logs "$container" || true
    docker rm -f "$container" || true
    docker volume rm "$volume" "$readable" "$private" "$populated" "$schema2" "$schema3" "$upgrade" "$rollback" "$schema4" "$upgrade4" "$rollback4" "$schema5" "$upgrade5" "$rollback5" "$schema6" "$upgrade6" "$rollback6" "${schema7_volumes[@]}" "$schema8" "$schema9" "$rollback8" "$receipt_restore" "$prior9" "$upgrade10" "$rollback9" "$failed10" "$corrected10" "$accepted10" "$upgrade11" "$rollback10" "$hot" "$fresh" || true
    docker volume rm "${staged_volumes[@]}" || true
    docker network rm "$network" || true
}
trap cleanup EXIT

docker network create --subnet 172.30.32.0/24 "$network"
for name in "$volume" "$readable" "$private" "$populated" "$schema2" "$schema3" "$upgrade" "$rollback" "$schema4" "$upgrade4" "$rollback4" "$schema5" "$upgrade5" "$rollback5" "$schema6" "$upgrade6" "$rollback6" "${schema7_volumes[@]}" "$schema8" "$schema9" "$rollback8" "$receipt_restore" "$prior9" "$upgrade10" "$rollback9" "$failed10" "$corrected10" "$accepted10" "$upgrade11" "$rollback10" "$hot" "$fresh" "${staged_volumes[@]}"; do
    docker volume create "$name"
done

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

fixture() {
    local data_volume="$1"
    shift
    docker run --rm --mount "type=volume,source=$data_volume,target=/data" \
        --mount "type=bind,source=$checks,target=/checks,readonly" \
        --entrypoint python hasset-check /checks/restore_fixture.py "$@"
}

restore_copy() {
    docker run --rm --mount "type=volume,source=$1,target=/source,readonly" \
        --mount "type=volume,source=$2,target=/data" \
        --mount "type=bind,source=$checks,target=/checks,readonly" \
        --entrypoint python hasset-check /checks/restore_fixture.py copy
}

store_operation() {
    docker exec -i --user 10001:10001 "$container" python - "$@" < "$checks/restore_fixture.py"
}

prepare_catalogue() {
    docker exec -i --user 10001:10001 "$container" python - <<'PY'
from uuid import uuid4
from hasset.database import DATABASE_PATH
from hasset.migration_review import prepare_migration, review_migration

review = review_migration(DATABASE_PATH)
command = dict(command=str(uuid4()), source_digest=review["digest"], prepared_by="synthetic")
receipt = prepare_migration(DATABASE_PATH, **command)
assert receipt["schema_version"] == review["schema"]
assert prepare_migration(DATABASE_PATH, **command) == receipt
after = review_migration(DATABASE_PATH)
assert {name: after["tables"][name] for name in review["tables"]} == review["tables"]
PY
}

refuse_newer_schema() {
    local volume_name="$1" old_image="$2"
    docker run --rm --user 10001:10001 \
        --mount "type=volume,source=$volume_name,target=/data" \
        --entrypoint python "$old_image" -c '
from hasset.database import DatabaseError, initialize
try:
    initialize()
except DatabaseError as error:
    assert "Unsupported database schema version" in str(error), error
else:
    raise AssertionError("Old candidate opened the newer data")
'
}

verify_identity() {
    docker top "$container" -eo pid,uid,gid,args | awk '
        /\/usr\/local\/bin\/gunicorn/ {
            if ($2 != 10001 || $3 != 10001) bad = 1
            found = 1
        }
        END {exit (!found || bad)}'
}

stop_app() {
    docker stop -t 45 "$container"
    check_logs
    docker rm "$container"
}

marker="$(seed_schema1 "$volume")"
fixture "$volume" configure 0644
restore_copy "$volume" "$readable"
fixture "$volume" configure 0600
restore_copy "$volume" "$private"

for restored in "$readable" "$private"; do
    before="$(fixture "$restored" fingerprint)"
    start_app hasset-failed-check "$restored"
    test "$(timeout 45 docker wait "$container")" = 1
    if [[ "$restored" == "$readable" ]]; then
        expected='HAsset startup stopped: Database is not owned by the App user'
    else
        expected='HAsset startup stopped: Database file preflight failed (EACCES)'
    fi
    docker logs "$container" 2>&1 | grep -Fx "$expected"
    test "$(fixture "$restored" fingerprint)" = "$before"
    docker rm "$container"
    start_app hasset-check "$restored"
    test "$(check_ingress 172.30.32.2 hasset-check allowed 11)" = "$marker"
    fixture "$restored" verify
    verify_identity
    stop_app
    echo "Copied schema 1 fixture migrated and preserved marker: $restored"
done

restore_copy "$volume" "$schema2"
start_app hasset-schema2-check "$schema2"
test "$(check_ingress 172.30.32.2 hasset-schema2-check allowed 2)" = "$marker"
record="$(store_operation populate)"
stop_app
restore_copy "$schema2" "$populated"
start_app hasset-check "$populated"
test "$(check_ingress 172.30.32.2 hasset-check allowed 11)" = "$marker"
fixture "$populated" verify
verify_identity
store_operation restore "$record"
model="$(store_operation create-model)"
stop_app
start_app hasset-check "$populated"
test "$(check_ingress 172.30.32.2 hasset-check allowed 11)" = "$marker"
fixture "$populated" verify
store_operation verify-model "$model"
stop_app
echo "Copied populated schema 2 fixture migrated to schema 11, supported writes as UID/GID 10001, and preserved its marker on restart"

restore_copy "$volume" "$schema3"
start_app hasset-schema3-check "$schema3"
test "$(check_ingress 172.30.32.2 hasset-schema3-check allowed 3)" = "$marker"
prior_model="$(store_operation create-model)"
stop_app
prior_fingerprint="$(fixture "$schema3" fingerprint)"
restore_copy "$schema3" "$upgrade"
start_app hasset-check "$upgrade"
test "$(check_ingress 172.30.32.2 hasset-check allowed 11)" = "$marker"
fixture "$upgrade" verify
asset="$(store_operation create-asset "$prior_model")"
stop_app
start_app hasset-check "$upgrade"
test "$(check_ingress 172.30.32.2 hasset-check allowed 11)" = "$marker"
store_operation verify-asset "$asset"
stop_app
test "$(fixture "$schema3" fingerprint)" = "$prior_fingerprint"
restore_copy "$schema3" "$rollback"
start_app hasset-schema3-check "$rollback"
test "$(check_ingress 172.30.32.2 hasset-schema3-check allowed 3)" = "$marker"
store_operation verify-model "$prior_model"
stop_app
echo "Cold populated schema 3 copy retained its model and marker on schema 11, and matching prior App and data supported rollback"

restore_copy "$volume" "$schema4"
start_app hasset-schema4-check "$schema4"
test "$(check_ingress 172.30.32.2 hasset-schema4-check allowed 4)" = "$marker"
schema4_model="$(store_operation create-model)"
schema4_asset="$(store_operation create-asset "$schema4_model")"
stop_app
schema4_fingerprint="$(fixture "$schema4" fingerprint)"

restore_copy "$schema4" "$upgrade4"
start_app hasset-check "$upgrade4"
test "$(check_ingress 172.30.32.2 hasset-check allowed 11)" = "$marker"
fixture "$upgrade4" verify
store_operation create-entities "$schema4_asset"
stop_app
start_app hasset-check "$upgrade4"
test "$(check_ingress 172.30.32.2 hasset-check allowed 11)" = "$marker"
store_operation verify-entities "$schema4_asset"
stop_app

test "$(fixture "$schema4" fingerprint)" = "$schema4_fingerprint"
restore_copy "$schema4" "$rollback4"
start_app hasset-schema4-check "$rollback4"
test "$(check_ingress 172.30.32.2 hasset-schema4-check allowed 4)" = "$marker"
store_operation verify-asset "$schema4_asset"
stop_app
echo "Cold schema 4 backup and matching App proved recovery. Schema 11 migration and writable restart preserved the original asset and marker."

restore_copy "$schema4" "$schema5"
start_app hasset-schema5-check "$schema5"
test "$(check_ingress 172.30.32.2 hasset-schema5-check allowed 5)" = "$marker"
store_operation create-entities "$schema4_asset"
store_operation seed-retired-entity "$schema4_asset"
schema5_entities="$(store_operation fingerprint-entities)"
stop_app
schema5_fingerprint="$(fixture "$schema5" fingerprint)"

restore_copy "$schema5" "$upgrade5"
start_app hasset-check "$upgrade5"
test "$(check_ingress 172.30.32.2 hasset-check allowed 11)" = "$marker"
test "$(store_operation fingerprint-entities)" = "$schema5_entities"
group="$(store_operation create-group)"
stop_app
start_app hasset-check "$upgrade5"
test "$(check_ingress 172.30.32.2 hasset-check allowed 11)" = "$marker"
store_operation verify-group "$group"
stop_app

test "$(fixture "$schema5" fingerprint)" = "$schema5_fingerprint"
restore_copy "$schema5" "$rollback5"
start_app hasset-schema5-check "$rollback5"
test "$(check_ingress 172.30.32.2 hasset-schema5-check allowed 5)" = "$marker"
test "$(store_operation fingerprint-entities)" = "$schema5_entities"
store_operation verify-entities "$schema4_asset"
stop_app
echo "Cold populated schema 5 backup and matching App proved recovery, including frozen reservations and a writable schema 11 restart."

restore_copy "$schema5" "$schema6"
start_app hasset-schema6-check "$schema6"
test "$(check_ingress 172.30.32.2 hasset-schema6-check allowed 6)" = "$marker"
group="$(store_operation create-group)"
schema6_catalogue="$(store_operation fingerprint-catalogue)"
stop_app
schema6_backup="$(fixture "$schema6" fingerprint)"

restore_copy "$schema6" "$upgrade6"
start_app hasset-check "$upgrade6"
test "$(check_ingress 172.30.32.2 hasset-check allowed 11)" = "$marker"
test "$(store_operation fingerprint-catalogue)" = "$schema6_catalogue"
store_operation declare-continuity
stop_app
start_app hasset-check "$upgrade6"
test "$(check_ingress 172.30.32.2 hasset-check allowed 11)" = "$marker"
store_operation verify-continuity
store_operation verify-group "$group"
stop_app

test "$(fixture "$schema6" fingerprint)" = "$schema6_backup"
restore_copy "$schema6" "$rollback6"
start_app hasset-schema6-check "$rollback6"
test "$(check_ingress 172.30.32.2 hasset-schema6-check allowed 6)" = "$marker"
test "$(store_operation fingerprint-catalogue)" = "$schema6_catalogue"
store_operation verify-group "$group"
stop_app
echo "Cold populated schema 6 backup restored with its matching App. Schema 11 preserved catalogue rows and supported a writable restart."

check_schema7_recovery() {
    local prior_image="$1" schema7="$2" upgrade7="$3" rollback7="$4"
    local attempt schema7_backup
    restore_copy "$schema6" "$schema7"
    start_app "$prior_image" "$schema7"
    test "$(check_ingress 172.30.32.2 "$prior_image" allowed 7)" = "$marker"
    attempt="$(store_operation seed-refresh-failure)"
    stop_app
    schema7_backup="$(fixture "$schema7" fingerprint)"

    restore_copy "$schema7" "$upgrade7"
    start_app hasset-check "$upgrade7"
    test "$(check_ingress 172.30.32.2 hasset-check allowed 11)" = "$marker"
    test "$(store_operation fingerprint-catalogue)" = "$schema6_catalogue"
    store_operation verify-refresh-failure "$attempt"
    stop_app

    test "$(fixture "$schema7" fingerprint)" = "$schema7_backup"
    restore_copy "$schema7" "$rollback7"
    start_app "$prior_image" "$rollback7"
    test "$(check_ingress 172.30.32.2 "$prior_image" allowed 7)" = "$marker"
    test "$(store_operation fingerprint-catalogue)" = "$schema6_catalogue"
    store_operation verify-refresh-failure "$attempt"
    stop_app
    echo "Candidate preserved the catalogue and failed attempt from a cold schema 7 copy. Restored original with $prior_image."
}
check_schema7_recovery hasset-schema7-check "${schema7_volumes[@]:0:3}"
check_schema7_recovery hasset-beta-two-check "${schema7_volumes[@]:3:3}"
check_schema7_recovery hasset-schema7-accepted-check "${schema7_volumes[@]:6:3}"

marker8="$(seed_schema1 "$schema8")"
start_app hasset-schema8-accepted-check "$schema8"
test "$(check_ingress 172.30.32.2 hasset-schema8-accepted-check allowed 8)" = "$marker8"
prior_model8="$(store_operation create-model)"
prior_asset8="$(store_operation create-asset "$prior_model8")"
prior_catalogue8="$(store_operation fingerprint-catalogue)"
stop_app
fixture "$schema8" configure 0600
prior_database8="$(fixture "$schema8" fingerprint)"

restore_copy "$schema8" "$schema9"
start_app hasset-check "$schema9"
test "$(check_ingress 172.30.32.2 hasset-check allowed 11)" = "$marker8"
test "$(store_operation fingerprint-catalogue)" = "$prior_catalogue8"
store_operation verify-asset "$prior_asset8"
store_operation create-excel-receipt
stop_app
receipt_fingerprint="$(fixture "$schema9" fingerprint)"
restore_copy "$schema9" "$receipt_restore"
start_app hasset-check "$receipt_restore"
test "$(check_ingress 172.30.32.2 hasset-check allowed 11)" = "$marker8"
store_operation verify-asset "$prior_asset8"
store_operation verify-excel-receipt
stop_app
test "$(fixture "$schema9" fingerprint)" = "$receipt_fingerprint"
test "$(fixture "$schema8" fingerprint)" = "$prior_database8"
restore_copy "$schema8" "$rollback8"
start_app hasset-schema8-accepted-check "$rollback8"
test "$(check_ingress 172.30.32.2 hasset-schema8-accepted-check allowed 8)" = "$marker8"
test "$(store_operation fingerprint-catalogue)" = "$prior_catalogue8"
store_operation verify-asset "$prior_asset8"
stop_app
echo "Schema 11 preserved a populated schema 8 cold backup and its paired rollback image. A receipt survived cold recovery."

seed_schema1 "$prior9" >/dev/null
docker run --rm --user 10001:10001 \
    --mount "type=volume,source=$prior9,target=/data" \
    --mount "type=bind,source=$checks,target=/checks,readonly" \
    -e PYTHONPATH=/opt/hasset --entrypoint python hasset-schema9-accepted-check \
    /checks/test_reported_groups.py seed-native /data/hasset/hasset.sqlite3
fixture "$prior9" configure 0600
prior_rows9="$(fixture "$prior9" fingerprint-schema-nine-rows)"
start_app hasset-schema9-accepted-check "$prior9"
marker9="$(check_ingress 172.30.32.2 hasset-schema9-accepted-check allowed 9)"
stop_app
restore_copy "$prior9" "$upgrade10"
restore_copy "$prior9" "$rollback9"
start_app hasset-check "$upgrade10"
test "$(check_ingress 172.30.32.2 hasset-check allowed 11)" = "$marker9"
test "$(store_operation fingerprint-schema-nine-rows)" = "$prior_rows9"
docker restart -t 45 "$container"
test "$(check_ingress 172.30.32.2 hasset-check allowed 11)" = "$marker9"
test "$(store_operation fingerprint-schema-nine-rows)" = "$prior_rows9"
stop_app
start_app hasset-schema9-accepted-check "$rollback9"
test "$(check_ingress 172.30.32.2 hasset-schema9-accepted-check allowed 9)" = "$marker9"
test "$(store_operation fingerprint-schema-nine-rows)" = "$prior_rows9"
stop_app
echo "Schema 11 preserved exact schema 9 rows and native operand bytes. Matching v1.1.0 App-only recovery passed."

# Exercise the exact previous stable App and a paired synthetic cold backup.
seed_schema1 "$accepted10" >/dev/null
docker run --rm --user 10001:10001 \
    --mount "type=volume,source=$accepted10,target=/data" \
    --mount "type=bind,source=$checks,target=/checks,readonly" \
    -e PYTHONPATH=/opt/hasset --entrypoint python hasset-schema10-accepted-check \
    /checks/test_reported_groups.py seed-native /data/hasset/hasset.sqlite3
fixture "$accepted10" configure 0600
start_app hasset-schema10-accepted-check "$accepted10"
accepted_marker10="$(check_ingress 172.30.32.2 hasset-schema10-accepted-check allowed 10)"
accepted_rows10="$(store_operation fingerprint-schema-ten-rows)"
stop_app
restore_copy "$accepted10" "$upgrade11"
restore_copy "$accepted10" "$rollback10"
start_app hasset-check "$upgrade11"
test "$(check_ingress 172.30.32.2 hasset-check allowed 10)" = "$accepted_marker10"
test "$(store_operation fingerprint-schema-ten-rows)" = "$accepted_rows10"
prepare_catalogue
test "$(check_ingress 172.30.32.2 hasset-check allowed 12)" = "$accepted_marker10"
test "$(store_operation fingerprint-schema-ten-rows)" = "$accepted_rows10"
docker restart -t 45 "$container"
test "$(check_ingress 172.30.32.2 hasset-check allowed 12)" = "$accepted_marker10"
test "$(store_operation fingerprint-schema-ten-rows)" = "$accepted_rows10"
stop_app
refuse_newer_schema "$upgrade11" hasset-schema10-accepted-check
start_app hasset-schema10-accepted-check "$rollback10"
test "$(check_ingress 172.30.32.2 hasset-schema10-accepted-check allowed 10)" = "$accepted_marker10"
test "$(store_operation fingerprint-schema-ten-rows)" = "$accepted_rows10"
stop_app
echo "Explicit schema 12 preparation preserved the v1.2.0 fixture. Its prior App refused newer data and recovered from its matching cold backup."

restore_copy "$accepted10" "$staged_backup"
start_app hasset-schema11-accepted-check "$staged_backup"
test "$(check_ingress 172.30.32.2 hasset-schema11-accepted-check allowed 11)" = "$accepted_marker10"
stop_app
restore_copy "$staged_backup" "$staged_prepared"
restore_copy "$staged_backup" "$staged_recovered"
start_app hasset-check "$staged_prepared"
test "$(check_ingress 172.30.32.2 hasset-check allowed 11)" = "$accepted_marker10"
prepare_catalogue
test "$(check_ingress 172.30.32.2 hasset-check allowed 12)" = "$accepted_marker10"
stop_app
refuse_newer_schema "$staged_prepared" hasset-schema11-accepted-check
start_app hasset-schema11-accepted-check "$staged_recovered"
test "$(check_ingress 172.30.32.2 hasset-schema11-accepted-check allowed 11)" = "$accepted_marker10"
test "$(store_operation fingerprint-schema-ten-rows)" = "$accepted_rows10"
stop_app
echo "Explicit preparation and paired recovery retained the populated beta.3 catalogue."

staged_fingerprint() {
    docker exec "$container" python -c '
from hashlib import sha256
from hasset.database import DATABASE_PATH, read_snapshot
with read_snapshot(DATABASE_PATH) as db:
    assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert db.execute("PRAGMA foreign_key_check").fetchone() is None
    assert db.execute("PRAGMA user_version").fetchone()[0] == 12
    assert db.execute("SELECT count(*) FROM catalogue_migration_reviews").fetchone()[0] == 1
    assert not db.execute("SELECT 1 FROM catalogue_activation").fetchone()
    print(sha256("\n".join(db.iterdump()).encode()).hexdigest())
'
}

start_app hasset-schema12-staged-check "$staged_prepared"
test "$(check_ingress 172.30.32.2 hasset-schema12-staged-check allowed 12)" = "$accepted_marker10"
docker exec "$container" python -c '
from uuid import uuid4
from hasset.database import DATABASE_PATH
from hasset.migration_intent import latest_migration_intent, preview_migration_intent, save_migration_intent
intent = latest_migration_intent(DATABASE_PATH)
command, reason = str(uuid4()), "Synthetic staged review before candidate update"
_, digest = preview_migration_intent(DATABASE_PATH, command=command, reason=reason, intent=intent)
save_migration_intent(DATABASE_PATH, command=command, reason=reason, intent=intent, digest=digest,
                      reviewed_by="synthetic")
'
staged_review="$(staged_fingerprint)"
stop_app
start_app hasset-check "$staged_prepared"
test "$(check_ingress 172.30.32.2 hasset-check allowed 12)" = "$accepted_marker10"
test "$(staged_fingerprint)" = "$staged_review"
docker restart -t 45 "$container"
test "$(check_ingress 172.30.32.2 hasset-check allowed 12)" = "$accepted_marker10"
test "$(staged_fingerprint)" = "$staged_review"
stop_app
echo "Updating and restarting the corrected candidate preserved the staged beta.4 review and catalogue."

start_app hasset-schema12-active-check "$active_compat"
test -n "$(check_ingress 172.30.32.2 hasset-schema12-active-check allowed 11)"
stop_app
docker run --rm --user 10001:10001 \
    --mount "type=volume,source=$active_compat,target=/data" \
    --mount "type=bind,source=$checks,target=/checks,readonly" \
    -e PYTHONPATH=/opt/hasset --entrypoint python hasset-schema12-active-check \
    /checks/activated_mode_fixture.py seed /data/hasset/hasset.sqlite3

activated_fingerprint() {
    docker exec -i "$container" python - fingerprint /data/hasset/hasset.sqlite3 < "$checks/activated_mode_fixture.py"
}

start_app hasset-schema12-active-check "$active_compat"
active_marker="$(check_ingress 172.30.32.2 hasset-schema12-active-check allowed 12 active-before)"
test -n "$active_marker"
active_fingerprint="$(activated_fingerprint)"
stop_app
start_app hasset-check "$active_compat"
test "$(check_ingress 172.30.32.2 hasset-check allowed 12 active-after)" = "$active_marker"
test "$(activated_fingerprint)" = "$active_fingerprint"
docker restart -t 45 "$container"
test "$(check_ingress 172.30.32.2 hasset-check allowed 12 active-after)" = "$active_marker"
test "$(activated_fingerprint)" = "$active_fingerprint"
stop_app
echo "The active update and restart routed old migration links to the catalogue and preserved the receipt, database and typed Analysis continuity."

seed_schema1 "$failed10" >/dev/null
docker run --rm --user 10001:10001 \
    --mount "type=volume,source=$failed10,target=/data" \
    --mount "type=bind,source=$checks,target=/checks,readonly" \
    -e PYTHONPATH=/opt/hasset --entrypoint python hasset-schema10-failed-check \
    /checks/test_reported_groups.py seed-failed-beta /data/hasset/hasset.sqlite3
fixture "$failed10" configure 0600
start_app hasset-schema10-failed-check "$failed10"
marker10="$(check_ingress 172.30.32.2 hasset-schema10-failed-check allowed 10)"
stop_app
prior_rows10="$(fixture "$failed10" fingerprint-schema-ten-rows)"
restore_copy "$failed10" "$corrected10"
start_app hasset-check "$corrected10"
test "$(check_ingress 172.30.32.2 hasset-check allowed 10)" = "$marker10"
test "$(store_operation fingerprint-schema-ten-rows)" = "$prior_rows10"
docker restart -t 45 "$container"
test "$(check_ingress 172.30.32.2 hasset-check allowed 10)" = "$marker10"
test "$(store_operation fingerprint-schema-ten-rows)" = "$prior_rows10"
stop_app
echo "Compatible startup and restart preserved the failed beta.1 schema 10 fixture exactly."
docker run --rm --user 10001:10001 \
    --mount "type=volume,source=$corrected10,target=/data" \
    --mount "type=bind,source=$checks,target=/checks,readonly" \
    -e PYTHONPATH=/opt/hasset --entrypoint python hasset-check \
    /checks/test_reported_groups.py refresh-corrected /data/hasset/hasset.sqlite3
start_app hasset-check "$corrected10"
test "$(check_ingress 172.30.32.2 hasset-check allowed 10)" = "$marker10"
stop_app


docker run --rm --user 10001:10001 \
    --mount "type=volume,source=$readable,target=/data" \
    --mount "type=bind,source=$checks,target=/checks,readonly" \
    --entrypoint python hasset-check /checks/restore_fixture.py make-hot
restore_copy "$readable" "$hot"
start_app hasset-check "$hot"
test "$(check_ingress 172.30.32.2 hasset-check allowed 11)" = "$marker"
store_operation verify-hot
stop_app
echo "SQLite recovered a copied hot rollback journal as the App user"

start_app hasset-check "$fresh"
test -n "$(check_ingress 172.30.32.2 hasset-check allowed 11)"
verify_identity
stop_app

expect_rejected() {
    local setup="$1" expected="$2" result
    if result="$(docker run --rm --tmpfs /data --entrypoint /bin/sh hasset-check \
        -ec "$setup; exec /bin/sh /opt/hasset/run.sh" 2>&1)"; then
        echo "Unsafe fixture unexpectedly started" >&2
        return 1
    fi
    printf '%s\n' "$result" | grep -Fx "$expected"
}

expect_rejected 'mkdir /data/hasset; ln -s /etc/passwd /data/hasset/hasset.sqlite3' \
    'HAsset storage preparation stopped: Unsafe database or journal entry; verify the App-only recovery set'
expect_rejected 'mkdir /data/hasset; touch /data/unexpected; ln /data/unexpected /data/hasset/hasset.sqlite3' \
    'HAsset storage preparation stopped: Unsafe database or journal entry; verify the App-only recovery set'
expect_rejected 'mkdir /data/other; ln -s /data/other /data/hasset' \
    'HAsset storage preparation failed (ENOTDIR)'
expect_rejected 'mkdir /data/hasset; touch /data/hasset/hasset.sqlite3; chown 12345:12345 /data/hasset/hasset.sqlite3' \
    'HAsset storage preparation stopped: Unsafe database or journal entry; verify the App-only recovery set'
expect_rejected 'mkdir /data/hasset; touch /data/hasset/hasset.sqlite3-wal' \
    'HAsset storage preparation stopped: Unexpected SQLite WAL sidecar; preserve it and verify the App-only recovery set'
expect_rejected 'mkdir /data/hasset; touch /data/hasset/hasset.sqlite3-journal' \
    'HAsset storage preparation stopped: SQLite journal has no database; preserve it and verify the App-only recovery set'
if readonly_result="$(docker run --rm --mount "type=volume,source=$populated,target=/data,readonly" hasset-check 2>&1)"; then
    echo 'Read-only mount unexpectedly started' >&2
    exit 1
fi
printf '%s\n' "$readonly_result" | grep -Fx 'HAsset storage preparation stopped: App-private data mount is read-only'

start_app hasset-check "$volume"
observed="$(check_ingress 172.30.32.2 hasset-check allowed 11)"
test "$observed" = "$marker"
check_ingress 172.30.32.4 hasset-check rejected
docker restart -t 45 "$container"
observed="$(check_ingress 172.30.32.2 hasset-check allowed 11)"
test "$observed" = "$marker"
docker stop -t 45 "$container"
check_logs
docker rm "$container"
start_app hasset-check "$volume"
observed="$(check_ingress 172.30.32.2 hasset-check allowed 11)"
test "$observed" = "$marker"
check_logs
echo "Protected diagnostics returned the original schema 1 marker after migration, restart and container replacement"
