You need to plan drive replacements from a evidence available cutoff.

Deliver executable /app/submission/run.sh INPUT_DIR OUTPUT_DIR with dependencies. Each offline invocation runs as nobody with 45s limit. Preserve the inputs. After, create OUTPUT_DIR if missing and regenerate reports there.

Use covered dates through cutoff, and Identify drives by (model,drive). Resolve each ticket's site and slot cutoff using valid_from inclusive and valid_to exclusive, a blank end is open, and decode model codes using catalog.

Then compare each nonblank SMART reading with that column's latest reading in preceding lookback_days calendar days. Assign first matching band: RISING for any increase, ALERT for any positive current reading, STABLE for any comparison, otherwise UNKNOWN.

At each landmark, follow drives observed without failure for horizon_days. Record FAILURE on reported failure or EXIT on exit_misses-th consecutive covered absence. A healthy sighting resets misses, otherwise record CENSORED at last sighting, measure elapsed calendar days from landmark.

You need to assign each ticket its first matching cutoff: UNMAPPED, INACTIVE (no cutoff reading), FAILED (cutoff failure), HOLD (flagged), otherwise ELIGIBLE.

So, exclude target drive from the cohort. Try FAMILY_BAND first, then BAND, falling back to FLEET if fewer than min_drives distinct drives exist. Split each drive's unit weight equally across episodes. Initialize survival at 1 and both incidences 0. From day 1 to horizon_days, skip zero-risk days, otherwise, add prior survival x event weight / active risk weight to FAILURE and EXIT incidences, then subtract both from survival. Round ppm halfup.

Then count wave days from cutoff. Compute preventable_ppm as horizon minus swap-day failure incidence, scaled by 1,000,000 and rounded once halfup. Keep only positive values swaps (preventable_ppm x loss_units minus 1,000,000 x full cost, including surcharges). Respect ticket windows, crew, budget, and site stock. Process arrivals before works and carries remaining stock forward. Limit the swaps to one per drive and one per site/wave/pod.

So, choose one channel upfront, pay channels.csv fee_units from budget_units in branches. Observe its dated signals through dispatch day, gated bulletins require unlock_sku installed before publication day. Missed bulletins expire, identical histories requires identical daily dispatches.

In policy.csv, ceiling is each scenario's optimum with advance knowledge, no channel, no fee, and full budget_units. Branch net_value equals total swap value minus 1,000,000 x fee_units. Then regret equals ceiling minus net_value, allocate tail_weight by descending regret, then ascending scenario_id, capped by scenario weight, minimize tail-weighted regret, maximize scenario-weighted net_value, then minimize scenario-weighted spend including fees. Across economic ties mark universal keys CORE, others FLEX. Select smallest channel, then lexicographically smallest sorted keys.

So, write ascending key order and integer numeric fields:

episodes.csv: landmark,model,drive,family,band,outcome,end_day
ticket_risk.csv: ticket_id,status,model,drive,family,band,cohort,n_episodes,n_drives,failure_ppm,exit_ppm,sku
dispatch.csv: scenario_id,ticket_id,wave,sku,preventable_ppm,minutes,cost_units,net_value,standing
policy.csv: scenario_id,channel,ceiling,net_value,regret,tail_units

You need to dispatch keys are (scenario_id,ticket_id,wave,sku). Repeat shared swaps per scenario, without scenarios.csv, channels.csv, bulletins.csv and policy.json's tail_weight may also be absent. Omit policy.csv, scenario_id and standing, maximize value, minimize spend, then minimize sorted keys lexicographically.

After UNMAPPED leave remaining fields blank, other ineligible rows retain only model, drive and family after status. Eligible rows include the requested SKU.