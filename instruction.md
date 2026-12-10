# Repair the maintenance database

Late installation records changed which drives were believed to occupy maintenance slots. Preserve the ability to reproduce past decisions while accepting corrected history. PostgreSQL 16 is already running; use `psql` (local socket, database `retirement`, role `agent`). Inspect the populated, read-only `legacy` schema with `\dt legacy.*` and `\d`. You own the `maintenance` schema.

Deliver `/app/submission/migrate.sql`, a self-contained SQL migration run with `psql -X -v ON_ERROR_STOP=1 -f`. It must migrate the existing database without changing `legacy`, and rerunning it must preserve accepted updates and require no cleanup. The verifier applies it as `agent` in a fresh copy.

### Baseline and reads

`legacy.slot_history` has nonoverlapping assignments per slot. At `2013-12-16T08:00:00Z` all baseline intervals become known. Convert each start into an assignment and each finite end without an adjoining start into a vacancy. Intervals are start-inclusive/end-exclusive.

Implement `maintenance.slots_as_of(date, timestamptz)` returning `(site text, slot text, model_code text, drive text)`. Include points with effective date and knowledge timestamp at or before the respective arguments. For each slot take the greatest effective date, then latest knowledge timestamp at that date. Omit vacant slots and slots without visible points. A correction to an earlier point does not erase later effective points. Use the supplied knowledge timestamp, not arrival order or server time.

### Writes

Implement `maintenance.ingest(jsonb) RETURNS integer`. Input is an array (possibly empty). Every object has exactly these keys: `event_id`, `site`, `slot`, `effective_on`, `learned_at`, `model_code`, `drive`. Values are nonblank JSON strings, except `model_code` and `drive` may both be JSON null to mark a vacancy. Dates must be valid `YYYY-MM-DD`; timestamps must be `YYYY-MM-DDTHH:MM:SS[.ffffff]Z` or use a PostgreSQL-supported `±HH:MM` offset (one to six optional fractional digits; hours 00–23, seconds 00–59). `learned_at` must be strictly after the baseline timestamp. The `(site,slot)` must exist in `legacy.slots`; nonvacant `(model_code,drive)` must exist in `legacy.drives`.

Event IDs are global and immutable. An identical replay (including duplicates within a batch) is a no-op; compare parsed timestamps by instant and other fields exactly. Conflicting reuse of an ID or two different IDs at the same `(site,slot,effective_on,learned_at)` is invalid. Return the number of newly accepted distinct IDs. Reject invalid input with a SQL error without accepting any part of that call. Support overlapping concurrent calls at PostgreSQL's default isolation without double-counting or partial writes. The caller controls commit/rollback.

`/opt/retirement/report AS_KNOWN_AT OUTPUT_DIR` is provided for inspection after migration. It calls `slots_as_of` in a read-only transaction at the policy cutoff and runs the supplied risk and dispatch optimizer. The verifier exercises this consumer with your SQL API; report logic, formatting and generation are handled entirely by supplied code.
