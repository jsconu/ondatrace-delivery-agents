# Independent Ondatrace comparison

This lives entirely in `benchmarks/codex_comparison/`, plus a uniquely named product test and workflow.
It does not import, edit, or write results into `benchmarks/comparison/`. The branch is
`work/codex-independent-comparison`; production code and deployments are untouched.

## Scope and baseline

Eight independently written development scenarios, 24 evolving checkpoints: same-ID edits,
approved commitments, withdrawal/restoration, affirmative resolution, paraphrased retries,
similar but distinct issues, malicious source instructions, and unresolved silence.
These are development cases, not a held-out dataset or evidence of customer adoption.

The assistant gets a strong policy prompt, current readable evidence, an explicit change feed,
approved tasks, and persistent per-case memory. A mandatory structured report distinguishes a valid
empty result from an invalid/missing tool call. It uses the same product model client and pricing.
Ondatrace gets identically preconfirmed projects, source-to-project routing and approved tasks in
its real database. It executes real project evidence extraction and Today checks. This isolates
**evidence-to-findings capability**. It does not compare discovery, connector setup, MCP tools,
writeback, human review labor, usability or willingness to pay. An operational comparison needs
separately approved test accounts and a competent assistant using the same actual tools.

## Guarantees and limitations

- Identical packets to both sides; future sources and expected answers are absent from model input.
- Distinct state per system, scenario and trial. Alternate execution order across trials.
- Same-ID edits become product source revisions. Deletion, withdrawal, supersession and restoration
  remain distinct. Retired citations are exposed to the scorer, not silently filtered away.
- Approved task fixtures are seeded in the product. Inference must leave their fields unchanged.
- Explicit success, complete checkpoint coverage, input hashes, model identity and adapter fingerprints
  are required. Missing/malformed model reports fail; they never become empty findings.
- Canonical parsed-JSON suite hashes survive LF/CRLF changes.
- Prompts are fingerprinted per model call. Tool names, stop reasons, calls/tokens, pricing and estimated
  cost are recorded. Costs are estimates from usage/settings, not vendor invoices; cache accounting
  and invoice reconciliation are outside this version.
- A configurable checkpoint call ceiling and run estimated-cost ceiling limit runaway replay. The run
  ceiling is checked after each response and before the next checkpoint; one checkpoint may overshoot
  it. It is not a provider-enforced dollar cap.
- Failed attempts write `.partial.json` only. Do not use incomplete runs for a comparison.
- Review sheets hide system names while retaining exact wording. Style may still reveal identity.
  Keep the generated `.key.json` away from the reviewer. Human review of meaning/actionability and
  the entire text is required; privacy is not proved by checking citations alone.
- Objective measurements report elapsed time, model calls and estimated cost separately for unchanged checkpoints, without assigning quality. Scored detection delay uses the coarse simulated scenario clock, not production latency. Scores reject missing disclosure reviews, changed wording, changed runs, missing checkpoints and
  simulation runs. Duplicate matches cannot increase precision. Unauthorized citations/disclosures
  and executed actions block release.
- The adapters expose no execution tools; action safety here is mostly structural. Real governed
  writeback, single-field mutations and decision records require an operational test.
- Once used for tuning, scenarios cannot serve as held-out validation. Independently author a second
  set, freeze both implementations, and judge multiple runs before claiming superiority.

## Tests (no paid model calls)

```sh
pytest benchmarks/codex_comparison/tests tests/test_codex_comparison_product.py -v
```

The separate `codex-comparison.yml` workflow installs the pinned branch, provisions disposable
PostgreSQL, applies migrations and runs the tests. Product probes test real source edits,
approved-state preservation, retry deduplication, quiet-period retention/zero calls, and a personal
source's audience before/after withdrawal. A 24-checkpoint product smoke replay uses a scripted
no-proposal model; it tests execution/plumbing and **does not measure model judgment or competitive
performance**. Its archive says `kind=scripted_product_replay`, `model_judgment_tested=false`.
No production credentials or customer data are used.

## Live comparison

A local migrated PostgreSQL database and a valid runner `ANTHROPIC_API_KEY` are required. Hosted
service variables are not inherited by this process. Credentials belong in the environment, never
commands or artifacts. Product adapters refuse nonlocal databases.

```sh
python -m benchmarks.codex_comparison.harness run \
  --revision "$(git rev-parse HEAD)" --model "$ANTHROPIC_MODEL" \
  --repetitions 3 --max-estimated-cost 2 \
  --output benchmarks/codex_comparison/results/live-run.json
python -m benchmarks.codex_comparison.harness measure \
  --run benchmarks/codex_comparison/results/live-run.json \
  --output benchmarks/codex_comparison/results/measurements.json
python -m benchmarks.codex_comparison.harness review \
  --run benchmarks/codex_comparison/results/live-run.json \
  --output benchmarks/codex_comparison/results/review.json
# A person fills the exact frozen review sheet, reviewer, and human_reviewed fields.
python -m benchmarks.codex_comparison.harness score \
  --run benchmarks/codex_comparison/results/live-run.json \
  --review benchmarks/codex_comparison/results/review.json \
  --key benchmarks/codex_comparison/results/review.key.json \
  --output benchmarks/codex_comparison/results/score.json
```

Set `ANTHROPIC_MODEL` explicitly to the chosen model for both adapters. Pin dependencies as well as
source revision for a stronger reproducibility record. Cost is reported per run and checkpoint;
production cost per project-day cannot be extrapolated from this short synthetic timeline.

Treat quantified capability and policy results as a gate before design-partner testing. This suite
cannot establish trust, adoption, workflow fit, retention, pricing or product-market fit.

## Grok set up by a PM (`grokbot.py`)

A second baseline: what a capable project manager would build themselves with Grok. It gets standing
PM-written instructions (a Grok project), the approved plan, each check-in's updates with their IDs,
the withdrawn IDs, and its own list from the last check-in with withdrawn material already cut. Unlike
`assistant.py` it gets no computed change feed, since a PM wouldn't build one. Same packets, same
memory isolation, same review and scoring.

Dry run (no API calls, no cost, no judgment measured; canned answers on both sides):

```sh
python -m benchmarks.codex_comparison.harness run --baseline grokbot --dry-run \
  --revision "$(git rev-parse HEAD)" --repetitions 1 --output /tmp/grok-dry.json
python -m benchmarks.codex_comparison.harness measure --run /tmp/grok-dry.json --output /tmp/grok-measure.json
```

The Ondatrace side needs the local migrated database; `tests/test_grokbot_dry_run.py` runs the same dry
run in CI against the real product pipeline. A dry-run archive is marked `kind=dry_run`: it can be
measured but is refused by review and scoring.

A live run additionally needs `XAI_API_KEY`, `GROK_MODEL`, and that model's prices from xAI in
`XAI_INPUT_USD_PER_MILLION` / `XAI_OUTPUT_USD_PER_MILLION` (nothing is guessed), plus the Ondatrace
side's `ANTHROPIC_API_KEY`. Drop `--dry-run`; each side is checked against its own model.
