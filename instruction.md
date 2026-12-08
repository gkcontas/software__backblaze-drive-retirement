# Backblaze drive retirement

Deliver executable `/app/submission/run.sh` and dependencies there, accepting input then output directories. Replay `/app/data` offline, refreshing reports without changing inputs. Input order varies.

Use covered days and (model,drive) identities. Match site/slot at cutoff, including placement start and excluding end. Blank ends stay open. Translate model codes via catalog.

Compare raw SMART 5,187,197 individually with their latest nonblank readings in the preceding `lookback_days` calendar days. Zero counts. In priority order, any increase gives RISING, any positive current value ALERT, any comparison STABLE, otherwise UNKNOWN.

Start episodes at nonfailed landmark sightings. Follow for `horizon_days` until FAILURE or the `exit_misses`th consecutive covered absence (EXIT). Sightings reset misses. Otherwise mark CENSORED at last sighting. Measure elapsed calendar days.

Apply cutoff statuses in order. UNMAPPED lacks placement, INACTIVE lacks reading, FAILED reports failure, HOLD is flagged, otherwise ELIGIBLE. Exclude the target drive. Try FAMILY_BAND then BAND, requiring `min_drives` distinct drives, otherwise FLEET. Within the cohort divide each drive's unit weight equally among its episodes. Estimate weighted Aalen-Johansen failure and exit risks. Same-day censorings remain at risk.

Window days start at cutoff. Honor site, inclusive ticket dates, compatible parts with surcharges, crew per window, budget, one swap per drive and per (site,pod,window). Site stock arrives before work and carries forward. Blank delivery scenarios apply everywhere. Round horizon risks and the horizon-minus-window failure risk difference to ppm, halves up. Select positive swaps. Value equals preventable ppm times loss minus a million times full cost.

Buy one bulletin channel upfront. Charge its fee against branch budget and a million per unit against value. Histories accumulate received (day,signal) pairs through today. Nonblank unlock_sku requires installation of that SKU before the issue day. Missed bulletins expire. Identical histories require identical ticket, wave and SKU choices that day. Stock must suffice in every branch.

Each scenario's ceiling is its optimal fee-free value with advance knowledge. Regret equals ceiling minus branch value. Order by decreasing regret then ascending scenario_id. Allocate `tail_weight` units down that order, up to each scenario's weight. Minimize allocated units times regret summed across scenarios, then maximize weighted branch value, then minimize weighted spend including fees. Break ties by channel then smallest sorted dispatch keys. CORE marks keys present in every economically tied policy before either tie-break. Others are FLEX.

Return exact CSV rows by ascending keys. Use integers.

- `episodes.csv` landmark,model,drive,family,band,outcome,end_day
- `ticket_risk.csv` ticket_id,status,model,drive,family,band,cohort,n_episodes,n_drives,failure_ppm,exit_ppm,sku
- `dispatch.csv` scenario_id,ticket_id,wave,sku,preventable_ppm,minutes,cost_units,net_value,standing
- `policy.csv` scenario_id,channel,ceiling,net_value,regret,tail_units

Dispatch keys are the first four columns. Repeat shared swaps per scenario. Without scenarios.csv maximize value, minimize spend, then choose the smallest sorted keys. Omit policy.csv, scenario_id and standing. Unmapped fields after status stay blank. Other ineligible tickets add only model, drive and family. ELIGIBLE shows requested SKU.
