#!/usr/bin/env bash
# Exercise the verifier as the configured user, independent of Docker health checks.
set -euo pipefail
cd "$(dirname "$0")/.."
image=${1:?Pass the locally built tests/ image}
user=$(python3 -c 'import tomllib; print(tomllib.load(open("task.toml", "rb"))["verifier"]["user"])')
work=$(mktemp -d)
cid=
cleanup() {
    if [[ -n "$cid" ]]; then docker rm -f "$cid" >/dev/null; fi
    rm -rf "$work"
}
trap cleanup EXIT
install -d -m 0755 "$work/submission"
install -m 0644 solution/migrate.sql "$work/submission/"
mount="type=bind,src=$work/submission,dst=/app/submission,readonly"

# Without a server, report a setup failure and never attempt the migration.
docker run --rm --network none --mount "$mount" --user "$user" \
    --entrypoint bash "$image" -ec '
    timeout 40s bash /tests/test.sh >/tmp/result 2>&1
    grep -Fq "Verifier setup failed: PostgreSQL" /tmp/result
    if grep -Fq "Migration failed" /tmp/result; then exit 1; fi
    grep -qx 0 /logs/verifier/reward.txt
'
echo "PASS unavailable PostgreSQL"

# Start the database late and run the full suite with the reference migration.
cid=$(docker run -d --network none --mount "$mount" --entrypoint sleep "$image" infinity)
docker exec --user "$user" "$cid" bash -ec '
    mkdir -p /logs/artifacts/workspace
    touch /logs/artifacts/workspace/probe
    rm /logs/artifacts/workspace/probe
    test ! -w /logs
    test ! -w /var/lib/retirement
'
docker exec -d "$cid" bash -c 'sleep 3 && exec /opt/retirement/db/service sleep infinity'
docker exec --user "$user" "$cid" bash -ec '
    timeout 300s bash /tests/test.sh
    cat /logs/verifier/reward.json
    grep -qx 1 /logs/verifier/reward.txt
'
echo "PASS artifact capture and delayed PostgreSQL startup"
