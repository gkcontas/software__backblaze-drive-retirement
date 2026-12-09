# Environment source

The telemetry is a deterministic extract of Backblaze Drive Stats 2013. It contains 230,457 daily observations across six HDD models from 2013-10-24 through 2013-12-17. The archive contributes the model, snapshot date, reported failure flag, and raw SMART attributes 5, 187 and 197. The extract pseudonymizes serials, retains drives by a stable hash, and keeps a partial feed for three simulated incomplete days. Retention is independent of a drive's failure outcome.

The calendar coverage flags, model groupings, replacement part compatibility, staged stock deliveries, delivery scenarios, likelihood weights, channel fees and carrier bulletins, maintenance windows, slot history, tickets, and dispatch policy are simulated for this benchmark. A reported exit is the benchmark's coverage-based inference.

Most simulated slot occupants are already in place at the start of the extract. Four slots have staggered handoffs before cutoff, and one is vacated without a recorded replacement. Observed dates anchor the synthetic placements, but the SMART archive does not establish any of these slot assignments, installations, or removals. A slot can still map to a drive with no cutoff reading.

- [Backblaze Drive Stats documentation and download index](https://www.backblaze.com/cloud-storage/resources/hard-drive-test-data#downloadingTheRawTestData)
- [Backblaze Drive Stats 2013 archive](https://f001.backblazeb2.com/file/Backblaze-Hard-Drive-Data/data_2013.zip)

The upstream archive has SHA-256 `7f5a53e79b16e695b4b034955806bb3bb194534b169f6eca460dfd3dc48096fe`. Regenerate the fixture with `python3 author/build_inputs.py /path/to/data_2013.zip environment/data` using Python 3.11 or newer.

The [Realism Review evidence](../environment/REALISM_REVIEW.md) contains eight complete calendar views, original archive row coordinates, and an all-row source-to-extract reconciliation. It is packaged for reviewers outside the runtime data directory.

The verifier Dockerfile builds with `tests/` as its context and uses `tests/data/`. After regenerating the fixture, mirror the inputs from `environment/data/` to `tests/data/` and confirm they match with `diff -qr environment/data tests/data`.
