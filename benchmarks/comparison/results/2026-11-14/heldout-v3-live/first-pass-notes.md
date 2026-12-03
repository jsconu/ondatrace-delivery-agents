# heldout-v3, live runs, 2026-11-14: first-pass reading

Three runs each of Ondatrace and the plain assistant on `benchmarks/comparison/heldout-v3.json` (10 cases, 30
checkpoints, 9 checkpoints with an expected catch, 6 distinct problems), on `claude-sonnet-5` and
`claude-haiku-4-5-20251001` through the API. Real cost: Ondatrace $2.26, assistant $0.76, **total $3.02**.

**Status.** Read by Claude (Fable 5.2), not blind and not human-reviewed; no harness judgment files. Runs are dirty
(untracked files). Ondatrace run 1 ran at `7339f3e5`; runs 2 and 3 ran after the reasoning pass was split into
gather/compose/apply (`12331799`), which the tests show behaves the same. v3 was written after reading v2 and
covers the same kinds of trap (a client question, slips inside float), so it is a check of the fixes, not an
independent test.

## Counts (a finding at an expect-nothing checkpoint = false alarm; at an expected checkpoint, matched by topic)

| | Ondatrace | Plain assistant |
|---|---|---|
| False alarms per run | 0, 0, 0 | 10-11 (11, 10, 10) |
| Expected checkpoints with a finding | 8, 8, 9 of 9 (25 of 27) | 9, 9, 9 of 9 (topic not checked) |
| Precision | 1.00 (25 of 25) | about 0.5 |
| Recall | 0.93 | about 1.00 |

Gate proposed earlier (not agreed by the owner): zero findings in quiet cases, met; precision 0.70 or better, met;
recall 0.95 or better, not met (0.93). The assistant flagged every client question, every in-float slip, the
declined request, the tight-but-feasible delivery and all record-keeping remarks.

## The two misses were caused by the new code checks

The adapter now records what each pass held back. Across all runs the checks held back exactly two findings, both real:
- Run 1, `licence_overrun`: the model labelled it `exposed` ("funding unverified"), so it was held back as
  nothing-broken-yet. The model judged the status wrongly.
- Run 2, `offline_promise`: the model gave a due/expected pair on a scope finding, expected before due, and the
  days-in-hand check (which I had widened to every kind) dropped it. Fixed: the check now applies to date and
  dependency only, with a test.
The earlier false alarms (client question as scope, in-float slips) did not reach the checks; the prompt change
stopped them at the source.

## Not fixed

The `exposed` label depends on the model's judgment; one budget overrun was labelled exposed. Watch it on the next run.
