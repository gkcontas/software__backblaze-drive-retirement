# Transfer reconciliation verification

`instruction.md` is the SQL contract. The baseline is the slot-history ledger, not an independent series of overrides. A legacy reinstall reclaims that drive from its temporary location; a work-order amendment can change the effective day as well as the entire set of legs.

For example, a three-drive cycle can make a smaller-ID transfer eligible later that same day. A competing transfer for the same drive then fails its pre-state check, and the winning transfer enables another move on the following day. A late amendment can rotate the other way instead: the cycle still runs, but the original dependent moves no longer fit. A withdrawal removes the cycle altogether, while old knowledge cutoffs still replay the original chain.

The SQL verifier compares full snapshots to a Python replay over the live legacy history. `tests/report_regressions.py` independently verifies the supplied optimizer, and the SQL suite also invokes the supplied report against historic and corrected inventory. To check targeted wrong implementations locally:

```sh
docker build -t retirement-verifier tests
python3 author/check_mutations.py retirement-verifier
```

## Partial scanner receipts

The FEN receipt is a simulated scan of real-telemetry candidates for December 16. Two slots share the same narrower raw-value filter; they can swap, while the third is forced by the batch constraint. The amendment records the original authored prefix `954` for S10, resolving the pair; withdrawal restores replay without that receipt. Receipts first become visible after the existing historical manifest examples, and are withdrawn before the later validation snapshots. The supplied report uses corrected occupancy, including the changed drive behind WR-011 and the vacancy and subsequent resolution behind WR-029; both tickets revert after withdrawal.

The migration report integration checks four knowledge cutoffs: immediately before the December 24 receipt, at that receipt, at the December 25 amendment, and at the December 26 withdrawal. At each cutoff the verifier independently reconstructs the expected SQL scan audit and inventory. It uses that inventory and the independent MILP to derive the expected report and compares every row of `episodes.csv`, `ticket_risk.csv`, `dispatch.csv`, and `policy.csv`.

The reference finds a full matching with augmenting paths, then temporarily removes and forbids each matched edge in turn. The remaining matching covers all but one slot. A replacement exists exactly when an augmenting path reaches a free drive, which may be the just-freed drive or a previously unmatched drive. This is polynomial, and the tests use independent exhaustive products only for small graphs. Same-day batches may share slots or drives: their audit fits are independent, and bytewise replay order determines occupancy. A later batch can clear a prior confirmation or reclaim its drive.

To verify all cases locally against the reference from the task root:

```sh
docker build -t retirement-verifier tests
docker run --rm --mount "type=bind,src=$PWD/solution,dst=/app/submission,readonly" retirement-verifier bash -c 'bash /tests/test.sh; test "$(< /logs/verifier/reward.txt)" = 1'
```
