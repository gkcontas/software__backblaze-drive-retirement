#!/bin/bash
set -euo pipefail

install -d /app/submission
install -m 0755 /solution/run.sh /app/submission/
install -m 0644 /solution/planner.py /solution/portfolio.py /app/submission/
/app/submission/run.sh /app/data /app/output
