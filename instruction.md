# Reconcile maintenance inventory

Deliver `/app/submission/migrate.sql`, applied as `agent` with `psql -X -v ON_ERROR_STOP=1 -f`. PostgreSQL 16 is running locally (database `retirement`). Inspect the populated read-only `legacy` schema; you own the existing `maintenance` schema, without database CREATE or TEMP privileges. Do not modify `legacy`. Rerunning the migration must preserve accepted records.

Implement `maintenance.ingest(jsonb) RETURNS integer`. Input is an array of objects with exactly `event_id`, `manifest_id`, `effective_on`, `learned_at`, `legs`. IDs are nonblank strings. Use valid `YYYY-MM-DD` dates and `YYYY-MM-DDTHH:MM:SS[.ffffff]Z` timestamps (or PostgreSQL-supported `+HH:MM` or `-HH:MM` offsets; 00-23 hours, 00-59 seconds, optional 1-6 fractional digits). Knowledge times must be strictly after `2013-12-16T08:00:00Z`.

`legs` is null for a withdrawal, otherwise a nonempty array of objects with exactly `site`, `slot`, `before`, `after`. Each registered `(site,slot)` appears at most once. Each before/after is null (vacant) or a registered `[model_code,drive]` pair of strings; site and slot are strings. Multiple legs may swap or cycle drives. Eligibility is checked on reads, not ingestion.

Event IDs are globally immutable. Identical retries count once, comparing timestamps by instant, legs regardless of order, and other values exactly. Different IDs cannot share a manifest ID and knowledge instant. Reject any invalid batch with a SQL error and no partial acceptance. Return the count of new distinct IDs, including withdrawals. Support overlapping concurrent calls at default isolation and leave commit/rollback to the caller.

Implement `maintenance.slots_as_of(date,timestamptz)` returning `(site text, slot text, model_code text, drive text)` in a read-only transaction. Before baseline knowledge time return nothing. Otherwise choose the latest revision of each manifest known by the cutoff (inclusive), ignoring receipt order. Then discard withdrawals and revisions effective after the requested date; never fall back to older revisions.

Replay from empty inventory through the requested date, by increasing effective day. At each day first apply legacy boundaries (intervals are start-inclusive/end-exclusive): clear all slots with a start or end that day, evict any starting drive from its current location, then install the starts. Legacy starts on a day have distinct drives.

Next repeatedly select the eligible remaining manifest for that day with the smallest manifest ID (bytewise order). It is eligible if all `before` values match current occupancy and replacing all its listed slots simultaneously with `after` leaves no drive in two slots. Apply it once and reconsider remaining manifests against the resulting state. When none are eligible, skip the rest permanently for this replay; do not carry them to another day. Return only occupied slots. A new knowledge cutoff can change earlier eligibility and cascade into later moves.

The provided `/opt/retirement/report AS_KNOWN_AT OUTPUT_DIR` reads this API for the existing risk and dispatch optimizer; only deliver SQL.
