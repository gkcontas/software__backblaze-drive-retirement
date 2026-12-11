#!/bin/bash
set -euo pipefail

/opt/retirement/db/service

install -d /app/submission
install -m 0644 /solution/migrate.sql /app/submission/
if [ "$(id -u)" -eq 0 ]; then
  exec runuser -u agent -- psql -X -v ON_ERROR_STOP=1 -f /app/submission/migrate.sql
fi
exec psql -X -v ON_ERROR_STOP=1 -f /app/submission/migrate.sql
