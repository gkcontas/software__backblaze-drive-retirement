#!/bin/bash
set -euo pipefail

install -d /app/submission
install -m 0644 /solution/migrate.sql /app/submission/
exec psql -U agent -X -v ON_ERROR_STOP=1 -f /app/submission/migrate.sql
