# Task 13280 Realism Review evidence

Each trajectory is a complete calendar view of one drive across the 55 supplied dates (2013-10-24 through 2013-12-17). These are purposefully contrasting examples. The benchmark runs from the full compressed input.

| Full calendar view | Model | Drive ID | Work order at cutoff | Cutoff reading | Extract rows | Example landmark / end / date |
| --- | --- | --- | --- | --- | ---: | --- |
| [01-target-rising](realism_review/01-target-rising.csv) | Hitachi HDS5C3030ALA630 | `d-636229fc50009983` | WR-027 | failure=0 | 52 | 2013-12-01 / CENSORED / 2013-12-15 |
| [02-target-quiet](realism_review/02-target-quiet.csv) | Hitachi HDS5C3030ALA630 | `d-3f272e1f1f03dd20` | WR-001 | failure=0 | 52 | 2013-12-01 / CENSORED / 2013-12-15 |
| [03-target-failed](realism_review/03-target-failed.csv) | ST3000DM001 | `d-3f45202989454991` | WR-030 | failure=1 | 52 | 2013-12-01 / CENSORED / 2013-12-15 |
| [04-target-absent](realism_review/04-target-absent.csv) | ST4000DM000 | `d-0f9120628944378e` | WR-029 | Absent | 44 | 2013-12-01 / EXIT / 2013-12-12 |
| [05-ordinary-failure](realism_review/05-ordinary-failure.csv) | ST3000DM001 | `d-1c22f6b82eeba592` | Ordinary | Absent | 46 | 2013-12-01 / FAILURE / 2013-12-11 |
| [06-ordinary-exit](realism_review/06-ordinary-exit.csv) | ST3000DM001 | `d-189232205a006640` | Ordinary | Absent | 38 | 2013-12-01 / EXIT / 2013-12-06 |
| [07-ordinary-censored](realism_review/07-ordinary-censored.csv) | ST3000DM001 | `d-00f48d3120541c78` | Ordinary | failure=0 | 55 | 2013-12-01 / CENSORED / 2013-12-15 |
| [08-ordinary-return](realism_review/08-ordinary-return.csv) | ST4000DM000 | `d-0a7e63bcede80c8d` | Ordinary | failure=0 | 50 | 2013-11-14 / EXIT / 2013-11-17 |

Start with the two Hitachi targets. The rising drive's raw SMART 5 goes from 41 on December 15 to 42 on December 16 while SMART 197 stays at 179. The quiet target has zero readings for those attributes. The failed target has a published failure on December 16 even with zero readings for SMART 5 and 197 that day. The ordinary failure has a published failure on December 11 after a rise in raw SMART 197 from 200 on December 6 to 1,432 on December 10.

For the ordinary exit, the last task sighting is December 2. The upstream file flags a failure on December 3, an uncovered day whose row was filtered out. The replay confirms exit on December 6 after the covered absences on December 4, 5 and 6. The absent target, by contrast, has no upstream failure flag within the supplied dates. The censored case stays healthy through December 15. The ordinary return is missing for three covered dates after November 14 and then reappears. Exit and censoring describe what the simulated coverage policy can infer from the task feed.

## Simulated slot histories

The slot ledger has 35 rows: 30 open incumbent assignments and 5 ended assignments. Handoffs occur on 2013-11-08, 2013-11-20, 2013-12-05, 2013-12-10. CRANE/S10 is vacant at cutoff, while FEN/S10 still maps to the absent target. The placements and changes are benchmark constructions, not recorded Backblaze operations; only the telemetry is sourced from the archive.

- Task `slot_history.csv` SHA-256 `425e474c248ce9541fe991063c6e56e979d49beaec409e59d56c4327d1f873cb`

## Upstream reconciliation

The row-by-row audit matched all 230,457 extract rows, including 53 published failure flags, across 6 models and 4,654 pseudonymized drives. It checked the selected row set plus the date, model, failure flag and all three raw SMART fields for each retained row. It also checked that every retained drive ID maps consistently to one full hash across the period.

Read the [counts by source model](realism_review/source_reconciliation.csv). The first two counts cover original records with nonempty serials for the six selected models and observed date range. The final two counts cover the benchmark extract.

For every nonblank source pointer in a trajectory, open `2013/<date>.csv` inside the source archive. `source_row` is the one-based data record position after the CSV header. The model and serial in that record yield the drive ID as `d-` plus hexadecimal characters 16 through 31 (zero-based) of SHA-256 over UTF-8 `model/serial_number`. Raw serials stay in the source archive.

`KEPT` means the displayed source failure flag and raw readings match the task row. `PARTIAL_FEED_FILTER` means the source readings exist and the coverage-day hash filter removed that row from the extract. `ABSENT` means the upstream day's CSV has no row for that model and serial. Blank raw readings are preserved. Only `KEPT` rows with `covered=1` enter the replay.

- Source archive SHA-256 `7f5a53e79b16e695b4b034955806bb3bb194534b169f6eca460dfd3dc48096fe`
- Task `smart.csv.gz` SHA-256 `14225ee5e8003c32c37b989ea9a9f78553cbce57c71b6b2923253f34db5b6b1a`
- [Backblaze Drive Stats documentation](https://www.backblaze.com/cloud-storage/resources/hard-drive-test-data#downloadingTheRawTestData)
- [Backblaze Drive Stats 2013 archive](https://f001.backblazeb2.com/file/Backblaze-Hard-Drive-Data/data_2013.zip)

## Evidence used by the risk replay

The six landmarks yield 26,407 episodes across 4,564 distinct drives, with 85 failures, 218 confirmed exits and 26,104 censored observations. One published failure can end more than one episode because the landmark windows overlap.

Nonblank readings in the extract are SMART 5 (230,457), SMART 187 (0), SMART 197 (230,457). SMART 187 is blank throughout this source extract. SMART 5 and 197 provide the numeric observations, alongside the published failure flags and the dated sightings.

[Episode counts by landmark](realism_review/episode_counts.csv)

Build these views from the task root with `python3 author/build_realism_review.py /path/to/data_2013.zip environment`. The reviewer files sit outside the data directory copied into the agent and verifier images.
