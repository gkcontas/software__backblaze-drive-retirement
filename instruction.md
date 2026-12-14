Even if a correction arrives tomorrow, "/opt/retirement/report AS_KNOWN_AT OUTPUT_DIR" must reproduce the inventory we saw at dispatch.

Submit only "/app/submission/migrate.sql". We use restricted "psql -X -v ON_ERROR_STOP=1 -f" as agent on PostgreSQL 16 (retirement). You own maintenance but lack database CREATE/TEMP. Legacy is read-only. Preserve events across reruns.

"maintenance.ingest(jsonb)" returns "integer". Accept an array of objects containing exactly "event_id", "manifest_id", "effective_on", "learned_at" and "legs". IDs must be nonblank strings. Use valid YYYY-MM-DD dates and YYYY-MM-DDTHH:MM:SS timestamps with Z or a PostgreSQL-supported +/-HH:MM offset. Hours run 00-23, minutes and seconds 00-59. Fractional seconds are optional. Reject more than six fractional digits without rounding. learned_at must be strictly after baseline 2013-12-16T08:00:00Z.

Null legs withdraw a manifest, otherwise send a nonempty array of objects containing exactly "site,slot,before,after". Use registered (site,slot) string pairs without duplicates per event. For before/after use registered [model_code,drive] string pairs or null for vacancies. Allow swaps/cycles. Check eligibility during replay.

Event IDs are globally immutable. Retries must match exactly except for leg order and equivalent timestamps. Enforce uniqueness on (manifest_id,learned_at). Reject invalid batches atomically with SQL errors. Count distinct new IDs including withdrawals (for empty list returns zero). Support concurrent overlapping calls at default isolation within caller transactions.

Both read-only functions return sets with ordered "text" columns.

- "maintenance.scan_audit(date,timestamptz)" returns "(batch_id,site,slot,status,model_code,drive)"
- "maintenance.slots_as_of(date,timestamptz)" returns occupied "(site,slot,model_code,drive)"

Choose the latest receipt per batch_id and revision per manifest_id known by timestamp. Discard withdrawals and future-effective changes without fallback.

Join "legacy.scan_batches"/"scan_slots" on (batch_id,received_at). Cover every slot with distinct drives matching effective-day Backblaze SMART, mapped model, literal prefix after d- and exact non-NULL raw 5/187/197 filters. Charge scan_evidence.mismatch_penalty per NULL or mismatched reading. For the second calibration, substitute scan_reweights.alternate_penalty only where supplied for (batch_id,received_at,site,slot,signal_id). Sum bigint costs per calibration across all batch components. Keep assignments whose larger total falls within scan_tolerances.tolerance (default zero per receipt) of the global minimum.

Without complete coverage, mark the batch's slots CONTRADICTORY. Otherwise mark each CONFIRMED if all retained assignments agree on its drive, else AMBIGUOUS. Unconfirmed identities are NULL.

Before baseline knowledge, return empty inventory. Otherwise replay from empty through the requested date. Each day, clear slots at both legacy interval boundaries [start,end), reclaim incoming drives elsewhere, then install starts. Audit batches independently. In ascending bytewise batch_id order clear scanned slots, reclaim confirmed drives elsewhere and install confirmations together. Unresolved slots stay vacant.

Then repeatedly apply that day's smallest eligible bytewise "manifest_id". Match every before value and preserve inventory-wide drive uniqueness after simultaneous updates. Recheck remaining moves after each success. Skip leftovers permanently.

Check how FEN-DEC16 and RELAY-DEC16 change the December 16 inventory as receipts arrive, get amended and are withdrawn.

Keep each combined audit and inventory snapshot under 8 seconds (2 CPUs, 4 GiB). Expect up to 128 slots and 153 candidates in dense batches, including spares and shortages. Account for 48-slot and 80-slot rotations near their tolerance boundaries. Recalibrated batches include small arbitrary graphs and 32 disjoint two-slot pairs with edge costs up to 16.
