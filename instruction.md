# Backblaze drive retirement

Executable file is here: /app/submission/run.sh"
Send the executable file and the dependecies.
Execute the "/app/data" offline, updating the reports without change the inputs.

Use the covered days and the identities (model and unit). Compare local of the cutoff, including the status of collocation and exclude the end.
Translate the codes of models by the catalog.

You need to compare the all values SMART 5187187 with the reads, nut not with the blank with "lookback_days" of calendar. Priorize order. Any increase result in "RISING", any actual positive value in "ALERT", any compation in "STABLE", and otherwise in "UNKNOWN".

Follow for "horizon_days" unitl FAILURE or exit_misees, consecctuve covered absense (EXIT). Thge observations restart the failures, otherwise, mark CENSORED the last observation. Measure the elapsed calendar days.

Apply cutoff statuses in order, and the NOT MAPPED don't has position. INACTIVE don't has reading. FAILURE report fail, and HOLD is flagged, otherwise ELIGIBLE. Try using FAMILY_BAND and after BAND, requiring "min_drives" units, otherwise FLEET. Divide the unit weight of each unit equally between the episodes. Same day censorings remain at risk.

Windows days status at cutoff.
Site stocks atrives before work and carries forward.
Select positive swaps, and value equals preventable ppm times loss minus a millio times full cost.

Missed bulletins expire.
Idenical histories require identical ticket, wave and SKU choices that day.
The stock must be suffice in every branch.

Each scenario's ceiling is its optimal fee-free value with advance knowledge.
Regret equals ceiling minus branch value.
Order by decreasing regret, then ascending scenario_id.
Allocate "tail_weight" units down that order, up to each scenario's weight.
Minimize allocated units times regret summed across scenarios, then maximize weighted branch value, then minimize weighted spend including fees.
Break ties by channel then smallest sorted dispatch keys. CORE marks keys present in every economically tied policy before either tie-break. The others are FLEX.

Return the rows with a CSV format, ordered by the keys with ASC. Use numbers integers.

- "episodes.csv" landmark,model,drive,family,band,outcome,end_day
- "ticket_risk.csv" ticket_id,status,model,drive,family,band,cohort,n_episodes,n_drives,failure_ppm,exit_ppm,sku
- "dispatch.csv" scenario_id,ticket_id,wave,sku,preventable_ppm,minutes,cost_units,net_value,standing
- "policy.csv" scenario_id,channel,ceiling,net_value,regret,tail_units

The dispatch keys are the first of four columns.
Repeat shared swaps per scenario, without scenarios.csv maximize value, minimize spend, then choose the smallest sorted keys.
You can omit policy.csv, scenario_id and standing.
And also, you can unmapped fields after status stay blank.
Other ineligible tickets add only these three: model, drive and family. ELIGIBLE shows requested SKU.