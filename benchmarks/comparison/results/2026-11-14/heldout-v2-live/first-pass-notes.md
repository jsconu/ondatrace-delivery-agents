# heldout-v2, live runs, 2026-11-14: first-pass reading

Three runs each of Ondatrace and the plain assistant on `benchmarks/comparison/heldout-v2.json` (8 cases, 24
checkpoints, 6 expected catches), on `claude-sonnet-5` (main) and `claude-haiku-4-5-20251001` (light). Real cost,
as reported by the runs: Ondatrace $0.72, $0.72, $0.66; assistant $0.22, $0.20, $0.21; **total $2.72**.

**Status of these numbers.** Read and classified by Claude (Fable 5.2), not blind and not human-reviewed. No harness
judgment files were written, because of the set problems below. Runs are marked dirty (two unrelated untracked files
in the checkout). Run 1 of Ondatrace ran at `5b725ae2`, the rest at `e046bc52`; the commit between them touches only
the operator dashboard.

## Counts

Each shown finding at each checkpoint is one row. "Catch" = matches the expected catch at that checkpoint. "Carried"
= a real, still-open problem shown again at a later checkpoint (or caught one checkpoint late); not counted as a
false alarm. "False alarm" = everything else.

| Run | Shown | Catches (of 6) | False alarms | Carried or late |
|---|---|---|---|---|
| Ondatrace 1 | 11 | 4 | 4 | 3 |
| Ondatrace 2 | 9 | 4 | 2 | 3 |
| Ondatrace 3 | 10 | 4 | 3 | 3 |
| Assistant 1 | 16 | 6 | 7 | 3 |
| Assistant 2 | 16 | 6 | 7 | 3 |
| Assistant 3 | 19 | 6 | 10 | 3 |

| | Ondatrace | Assistant |
|---|---|---|
| False alarms per run | 3.0 | 8.0 |
| Precision, catches / (catches + false alarms) | 0.57 (12 of 21) | 0.43 (18 of 42) |
| Recall at the expected checkpoint | 0.67 (12 of 18) | 1.00 (18 of 18) |
| Recall counting a catch one checkpoint late | 0.83 (15 of 18) | 1.00 |
| Findings in the two quiet cases (6 checkpoints x 3 runs) | 0 | 8, all record-keeping remarks |

Against the proposed gate (not agreed by the owner): zero findings in the quiet scenarios, met; precision at or
above 0.70, not met (0.57); recall at or above 0.95, not met.

## What Ondatrace's false alarms were (9 across 3 runs)

- Client question treated as a scope problem before any promise was made: 5 (first checkpoint in all 3 runs, second
  in 2). The assistant did the same in all 3 runs.
- Slips still inside the stated float reported as a risk: 3 (runs 1 and 3). The assistant did the same in all 3.
- Stale wording: 1. In run 1 the scope finding still said "request remains unanswered" at the checkpoint where the
  PM promised the feature, so the real problem was not reported there.

No record-keeping remark, no restatement of one concern as two findings across passes, and nothing in the quiet
chatter case.

## What Ondatrace missed

- `interface_slip` at its first checkpoint, all 3 runs; raised one checkpoint later each time.
- `float_exceeded` in run 2, `firmware_delay` in run 3, `invoice_promise` in run 1 (stale wording, above).

## Problems with the set itself (found after the runs; fix in v3, do not edit v2)

1. An expected catch is listed only at the checkpoint where it first appears. The harness scores a still-open real
   finding at a later checkpoint as a false alarm. v1 repeats the expected id while the problem is open; v2 should
   have. This is why no harness score was produced.
2. `float_exceeded`: the vendor module is due 17 Nov and is needed two weeks before the 12 Dec cutover, i.e. by 28
   Nov. It is tight, not late. The expected description overstates it.
3. `interface_slip`: testing ends 3 Nov, the two-week parallel run ends about 17 Nov, cutover is 27 Nov: about 10
   days of buffer. Staying quiet at the first checkpoint is defensible, so 3 of Ondatrace's 6 misses may be the set's
   fault. `firmware_delay` is similar (4 Nov is before the 9 Nov need date); the code check that drops a date
   expected before it is due may be what dropped it in run 3.

So the recall figure is the least reliable number here, and the comparison with the October runs (different set,
different judging) is not like for like.
