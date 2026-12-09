You need to plan drive replacements using evidence through cutoff.

Deliver executable /app/submission/run.sh INPUT_DIR OUTPUT_DIR with dependencies. Each offline invocation runs as nobody with 45s limit. Preserve inputs. Create OUTPUT_DIR if missing and regenerate reports there.

Use covered dates through cutoff. Identify drives by (model,drive). Resolve ticket site/slot at cutoff: valid_from inclusive, valid_to exclusive, blank end open. Decode model codes using catalog.

Compare each nonblank SMART reading with the latest earlier nonblank reading in the same column within lookback_days calendar days. Zero is valid. Assign first matching band: RISING for any increase, ALERT for any positive current reading, STABLE for any comparison, otherwise UNKNOWN.

At each landmark, follow only drives with failure=0 that date, even after earlier failure=1, for horizon_days. Record FAILURE on reported failure or EXIT on exit_misses-th consecutive covered absence. A healthy sighting resets misses. Otherwise record CENSORED at last sighting. Measure elapsed calendar days from landmark.

Assign each ticket its first matching status: UNMAPPED (no valid site/slot assignment at cutoff), INACTIVE (no cutoff reading), FAILED (cutoff failure), HOLD (flagged), otherwise ELIGIBLE.

Exclude target drive from cohort. Try FAMILY_BAND first, then BAND, falling back to FLEET if fewer than min_drives distinct drives exist. Split each drive's unit weight equally across episodes. Initialize survival at 1 and both incidences 0. From day 1 to horizon_days, skip zero-risk days, otherwise, add prior survival x event weight / active risk weight to FAILURE and EXIT incidences, then subtract both from survival. Round ppm halfup.

Count wave days from cutoff. Compute preventable_ppm as horizon minus swap-day failure incidence, scaled by 1,000,000 and rounded once halfup. Keep only positive-value swaps (preventable_ppm x loss_units minus 1,000,000 x full cost, including surcharges). Respect ticket windows, crew, budget, and site stock. Process arrivals before work and carry remaining stock forward. Limit swaps to one per drive and one per site/wave/pod.

With scenarios.csv choose one channel upfront, pay channels.csv fee_units from budget_units in branches. Observe its dated signals through dispatch day. Gated bulletins require unlock_sku installed before publication day. Missed bulletins expire, identical histories require identical daily dispatches.

In policy.csv, ceiling is each scenario's optimum with advance knowledge, no channel, no fee, and full budget_units. Branch net_value equals total swap value minus 1000000 x fee_units. Then regret equals ceiling minus net_value, allocate tail_weight by descending regret, then ascending scenario_id, capped by scenario weight, minimize tail-weighted regret, maximize scenario-weighted net_value, then minimize scenario-weighted spend including fees. Across economic ties mark universal keys CORE, others FLEX. Select smallest channel, then lexicographically smallest sorted keys.

Write ascending key order and integer fields:

episodes.csv: landmark,model,drive,family,band,outcome,end_day
ticket_risk.csv: ticket_id,status,model,drive,family,band,cohort,n_episodes,n_drives,failure_ppm,exit_ppm,sku
dispatch.csv: scenario_id,ticket_id,wave,sku,preventable_ppm,minutes,cost_units,net_value,standing
policy.csv: scenario_id,channel,ceiling,net_value,regret,tail_units

Dispatch keys: (scenario_id,ticket_id,wave,sku). With scenarios.csv, write policy.csv and include scenario_id and standing in dispatch.csv. Repeat shared swaps per scenario. Only without scenarios.csv, omit policy.csv, scenario_id and standing; maximize value, minimize spend, then minimize sorted keys lexicographically. Then channels.csv, bulletins.csv and policy.json's tail_weight may be absent.

After UNMAPPED leave remaining fields blank, other ineligible rows retain only model, drive and family after status. Eligible rows include the requested SKU.
