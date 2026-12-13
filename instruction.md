Deliver only /app/submission/migrate.sql, applied as agent via psql -X -v ON_ERROR_STOP=1 -f. Inspect local PostgreSQL 16 database retirement. Legacy is read-only; agent owns maintenance, lacks database CREATE and TEMP. Reruns preserve accepted records.

maintenance.ingest(jsonb) RETURNS integer accepts an object array with exactly event_id, manifest_id, effective_on, learned_at, legs per object. IDs are nonblank strings; dates valid YYYY-MM-DD strings. Timestamp strings use YYYY-MM-DDTHH:MM:SS[.ffffff]Z or replace Z with PostgreSQL-supported +HH:MM or -HH:MM. Hours 00-23; minutes/seconds 00-59; optional fractions 1-6 digits. learned_at strictly follows baseline 2013-12-16T08:00:00Z.

Null legs withdraws; otherwise require nonempty object array with exactly site, slot, before, after per leg. Each registered (site,slot) appears at most once; both strings. Before/after are null (vacant) or registered [model_code,drive] string pairs. Allow swaps and cycles; check eligibility only on reads.

Event IDs are globally immutable. Count identical retries once: compare timestamp instants, unordered legs, other values exactly. Distinct event IDs cannot share (manifest_id, knowledge instant). Reject invalid batches atomically with SQL errors. Return new distinct ID count including withdrawals. Support concurrent overlapping calls at default isolation; callers control commit/rollback.

Read-only APIs (all output columns text): maintenance.scan_audit(date,timestamptz) returns (batch_id, site, slot, status, model_code, drive); maintenance.slots_as_of(date,timestamptz) returns occupied (site, slot, model_code, drive). Join legacy.scan_batches and legacy.scan_slots on (batch_id,received_at). Choose latest receipt per batch_id and latest knowledge instant per manifest_id at or before requested knowledge, regardless of insertion order. Then discard withdrawals and future-effective revisions without fallback.

Candidates require legacy.smart telemetry on the batch's effective day even with null filters. Match model via legacy.models, literal prefix immediately after d-, and supplied raw 5/187/197 values exactly (blanks cannot match; null filters unconstrained). Assign distinct devices across the entire batch. Audit each selected scan row: CONTRADICTORY if no complete assignment exists, CONFIRMED if its device is fixed across all complete assignments, otherwise AMBIGUOUS. Return confirmed identities; otherwise both identity columns SQL NULL.

Inventory is empty before baseline knowledge. Otherwise replay from empty through requested day. Daily clear slots at legacy starts and ends (start-inclusive/end-exclusive), reclaim starting devices elsewhere, then install starts (distinct devices). Scan revisions are structurally valid with unique slots; audit overlapping batches independently. Apply batches in ascending bytewise batch_id order: clear scanned slots, reclaim confirmed devices elsewhere, install confirmations simultaneously. Unresolved slots remain vacant until later replay changes them.

Then repeatedly apply the eligible remaining manifest with smallest bytewise manifest_id that day. Befores must match occupancy; simultaneous afters must leave no duplicate devices. Reconsider unapplied manifests after each application; permanently skip leftovers when none qualify. Later manifests may move confirmed devices; knowledge changes can cascade.

Public example: maintenance.scan_audit('2013-12-16','2013-12-24T09:00:00Z') for FEN-DEC16/FEN returns S04 CONFIRMED S15B d-95844de9bdb47e24; S10 and S11 AMBIGUOUS with null identities.

Scale: one combined audit and occupied-slots SQL query must finish under PostgreSQL's 8-second statement timeout (2 CPUs, 4 GiB). One batch has 128 slots sharing 153 candidate drives plus a slot with a separate unique candidate; another has 47 sharing 46. Expect 128 AMBIGUOUS, one CONFIRMED, 47 CONTRADICTORY; only the fixed slot occupied among these slots.

/opt/retirement/report AS_KNOWN_AT OUTPUT_DIR uses inventory for risk and dispatch.
