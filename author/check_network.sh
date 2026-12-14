#!/usr/bin/env bash
# Smoke-test both network layouts using only the task images and submitted SQL.
set -euo pipefail
cd "$(dirname "$0")/.."
project="retirement-check-$$"
client="$project-client"
compose=(docker compose -p "$project" -f environment/docker-compose.yaml)
cleanup() {
    "${compose[@]}" down --volumes --rmi local >/dev/null
    docker image rm "$client" >/dev/null
}
trap cleanup EXIT
probe=$(python3 -c 'import tomllib; print(tomllib.load(open("task.toml","rb"))["environment"]["healthcheck"]["command"])')
docker build --quiet -t "$client" environment
"${compose[@]}" build inventory
for layout in bridge shared; do
    "${compose[@]}" up -d --wait --wait-timeout 60 inventory
    db=$("${compose[@]}" ps -q inventory)
    if [[ "$layout" == bridge ]]; then
        network="${project}_default"
    else
        network="container:$db"
    fi
    docker run -i --rm --network "$network" -v "$PWD/solution:/solution:ro" \
        -e "PROBE=$probe" -e "LAYOUT=$layout" "$client" bash -seu <<'CHECK'
test "$(id -un)" = agent
test "$(sh -c "$PROBE")" = 1
query() { psql -XAtq -v ON_ERROR_STOP=1 -c "$1"; }
test "$(query 'SELECT session_user,current_database(),count(*) FROM legacy.smart')" = 'agent|retirement|230457'
test "$(query "SELECT has_table_privilege('legacy.smart','INSERT')")" = f
if psql -XAtq -U postgres -c 'SELECT 1' 2>/dev/null; then exit 1; fi
server=$(query 'SELECT host(inet_server_addr())')
if [[ "$LAYOUT" == shared ]]; then
    test "$server" = 127.0.0.1
else
    test "$server" != 127.0.0.1
fi
bash /solution/solve.sh
test "$(query "SELECT count(*) FROM maintenance.slots_as_of('2013-12-16','2013-12-24T09:00:00Z')")" -gt 0
/opt/retirement/report 2013-12-24T09:00:00Z /app/output
for csv in episodes ticket_risk dispatch policy; do test -s "/app/output/$csv.csv"; done
echo "PASS $LAYOUT via $server: healthcheck, roles, migration, snapshot and report"
CHECK
    "${compose[@]}" down --volumes
done
