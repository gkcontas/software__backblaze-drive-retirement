# Transfer reconciliation verification

`instruction.md` is the SQL contract. The baseline is the slot-history ledger, not an independent series of overrides. A legacy reinstall reclaims that drive from its temporary location; a work-order amendment can change the effective day as well as the entire set of legs.

For example, a three-drive cycle can make a smaller-ID transfer eligible later that same day. A competing transfer for the same drive then fails its pre-state check, and the winning transfer enables another move on the following day. A late amendment can rotate the other way instead: the cycle still runs, but the original dependent moves no longer fit. A withdrawal removes the cycle altogether, while old knowledge cutoffs still replay the original chain.

The SQL verifier compares full snapshots to a Python replay over the live legacy history. `tests/report_regressions.py` independently verifies the supplied optimizer, and the SQL suite also invokes the supplied report against historic and corrected inventory. To check targeted wrong implementations locally:

```sh
docker build -t retirement-verifier tests
python3 author/check_mutations.py retirement-verifier
```
