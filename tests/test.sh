#!/bin/bash

mkdir -p /logs/verifier
chmod 0700 /tests
/opt/retirement/db/service python3 -I -m pytest -x /tests/test_scans.py /tests/test_outputs.py /tests/report_regressions.py -rA

if [ $? -eq 0 ]; then
  echo 1 > /logs/verifier/reward.txt
  echo '{"reward": 1.0, "resolved": 1}' > /logs/verifier/reward.json
else
  echo 0 > /logs/verifier/reward.txt
  echo '{"reward": 0.0, "resolved": 0}' > /logs/verifier/reward.json
fi
