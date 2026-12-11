#!/bin/bash
set -euo pipefail
/opt/retirement/db/service
exec "$@"
