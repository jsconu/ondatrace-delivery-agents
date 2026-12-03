# Daily analysis, long-term performance and pilot value

This separate evaluation package covers five questions without changing production
agents, schedules, billing, Today, schema or model routing:

1. What do frequent, evening, evening + morning and evening + manual reasoning cost?
2. Which updates become stale or miss their decision deadlines under each cadence?
3. How does the real reviewed-history memory reader behave as history grows?
4. Can future agent outputs be evaluated against new frozen cases outside the
   existing stand-in's parsing rules?
5. What can a pilot demonstrate about useful items, review effort, actions and costs?

Read [RESULTS.md](RESULTS.md) for the completed offline run. Generated artifacts are
under `results/`. No model API calls were used. Projected dollars are not actual bills.

## Economics

```sh
PYTHONPATH=src python -m benchmarks.daily_value.run offline \
  --out benchmarks/daily_value/results/offline-v1.json
```

`economics-v1.json` freezes prices checked on 2026-10-08 UTC against the official
[OpenAI pricing page](https://developers.openai.com/api/docs/pricing) and
[Claude pricing page](https://platform.claude.com/docs/en/about-claude/pricing).
Main choices are Sonnet 5, GPT-6.1 Sol and Opus 5.5; the light tier remains Haiku 4.5
to match the inspected configuration. This is a separate diagnostic price table,
not a change to the product's model registry or routing.

Profiles describe 60, 300 and 1,500 messages per workday. They assume 1, 3 and 10
authorized reasoning audiences respectively. Every audience receives all the raw
tokens in this deliberately conservative overlap assumption. This multiplier is
not a count of users. Arrival times include overnight and late-day work. Empty
intervals make no paid reasoning call.

Daily messages exceed one packet: an 8,000-token new-content capacity forces
multiple calls. Each has a 12,000-token stable instruction/memory prefix and
explicit output assumptions. Classification, meeting extraction and existing
project-cycle/digest-like calls remain billable under all schedules. Monthly chat,
industry search and tool fees are not comprehensively represented. Deferred tail
work is separately costed rather than disappearing from an evening estimate.
Retry costs are an expected 3% allowance, not measured failures.

Two cache scenarios are reported, cache off and idealized one-hour reuse. Misses
pay each model's configured cache-write premium; hits pay its cache-read rate.
This does not establish provider cache retention or actual hit probability. Batch
discounts apply only to reasoning. The batch result is an optional price scenario:
batch completion may be too late for a morning briefing. The official
[OpenAI batch guide](https://developers.openai.com/api/docs/guides/batch) documents
a completion window up to 24 hours. A deadline-aware fallback would add cost.

Replace synthetic message tokens with recorded, timestamped classification input
in an explicitly supplied JSON array:

```json
[
  {"at":"2026-10-02T10:15:00-06:00","input_tokens":150,"classification_output_tokens":40}
]
```

```sh
PYTHONPATH=src python -m benchmarks.daily_value.run offline \
  --input /path/to/recorded-trace.json --config /path/to/economics.json \
  --out /path/to/replayed-projection.json
```

Rows must fall within the configured window. This replays token volumes against
cadences, not invoices or recorded model output quality; other workloads still
use profile assumptions. The existing comparison artifacts did not provide real
pilot token telemetry, so committed outputs use synthetic profiles throughout.
Illustrative licenses, included AI budgets, 1.25x overage and support costs are
sensitivity inputs. Contribution margins exclude acquisition/development/taxes;
the assumed 70% contribution target is not an industry benchmark or sale price.

## Freshness and the frozen evaluation cases

`suite-v1.json` contains 18 new developer-authored cases with authored timestamps,
explicit transitions, evidence, decision deadlines and checkpoint answer keys.
It spans a weekend and Denver's fall DST change. The SHA-256 in `suite-v1.sha256`
was recorded before execution; changing expectations requires a new suite version.
Cases include overnight failures, changed allocations/dates, same-ID edits,
negative/unrelated resolution wording, old dependencies, cross-tool contradictions,
permission withdrawal and authorized replacement evidence.

The replay uses the explicit transitions as an **ideal-understanding oracle**.
It assumes a five-minute processing delay from the snapshot boundary. Events
arriving during processing wait for the next run. Evening/morning schedules are
weekdays at 17:00/08:00 in the organization's timezone; frequent checks run every
30 minutes throughout the week. Manual refreshes are preselected and not priced
per user seat. Free permission/withdrawal handling is assumed immediate.
No natural-language model or Ondatrace stand-in interprets this answer key.

Cases deliberately stress freshness failure; their counts are not estimates of
customer prevalence. A checkpoint omission is separate from missing a deadline.
The same oracle could be used for Ondatrace or a generic agent: it establishes
schedule-induced limits only, not product superiority. These new cases are
independent of production regex heuristics, **not independently authored by a
third party**, and are not held out from this evaluator's author.

Export identical answer-free packets for later paired evaluation:

```sh
PYTHONPATH=src python -m benchmarks.daily_value.run packets \
  --out /tmp/daily-agent-packets.json
```

Packets contain only evidence available by that checkpoint, with same-ID source
edits replacing the old body and withdrawn source text omitted. Answer keys,
oracle operations/revisions and categories are stripped. Feed both systems the
same packets chronologically with equivalent memory, tools and cost limits.
Randomize system labels before human review. Human reviewers must normalize
narrative findings to frozen concern IDs, revisions and cited source IDs; the
scorer does not pretend to judge semantic text.

Normalized prediction shape:

```json
{
  "midday_blocker": {
    "before_decision": [
      {"concern":"midday","revision":1,"evidence_ids":["midday_source"]}
    ]
  }
}
```

```sh
PYTHONPATH=src python -m benchmarks.daily_value.run score \
  --input /path/to/normalized-predictions.json --out /tmp/scored.json
```

Missing checkpoints count as misses. A duplicate never earns another credit.
Forbidden, fabricated or future source references block correctness credit and
fail the privacy release gate regardless of aggregate recall. Quiet checkpoints
also count unsupported outputs. Scoring identifies timing/revision/source errors;
blinded human review remains necessary for correctness, usefulness and severity.

## Memory scale

```sh
APP_ENV=local DATABASE_URL=postgresql://...localhost... PYTHONPATH=src \
python -m benchmarks.daily_value.run scale --sizes 1000 5000 20000 \
  --years 3 --repeat 3 --out /tmp/memory-scale.json
```

Uses the existing local-only diagnostic setup and the real viewer-scoped
`build_memory()` reader. It bulk-seeds approved changes plus linked decisions
across 12 projects. Each size runs in its own transaction and rolls back even
when seeding or measurement fails. The existing local-database guard rejects
remote hosts and non-local application environments. Migrations through 117
were applied to a local ephemeral PGlite database for the committed run; its
socket adapter used `psycopg` with `prepare_threshold=None`. Native PostgreSQL
does not need that adapter workaround.

Measures repeated traced wall time, a separate first untraced read, SQL client
execute time, query counts, rows fetched, peak Python allocations, returned JSON
size and representative query plans. Tracing itself adds overhead. These are
local diagnostics, not latency SLAs or database/server memory figures. JSON
chars/4 is an estimate of serialization size, not actual model input tokens.
The reader scans all eligible approved history; bounded result size does not
mean bounded database work. This measures reviewed-change memory, not fact
ranking or semantic retrieval quality. Verify the bottleneck on native PostgreSQL
before choosing indexes, normalized decision links, or incremental read models.

## Pilot reporting

```sh
PYTHONPATH=src python -m benchmarks.daily_value.run pilot \
  --input /path/to/pilot-export.json --out /tmp/pilot-report.json
```

Without `--input`, a clearly synthetic demonstration is used. Its report counts
latest assessments by person/item, unique reviewed items, useful feedback,
disagreeing feedback, measured review time and unknown time. It distinguishes
self-reported follow-through from evidence-attested completed actions. IDs and
source text are absent from report output.

The JSON export format is illustrated in `pilot-example-v1.json`. Cost per useful
item requires `coverage.matched_workload` and `coverage.complete_review_capture`
to be true, plus useful feedback. All-in cost additionally requires explicit AI,
infrastructure, support and setup costs. A time baseline requires matched workload
and complete time capture; it still does not establish causality. Latest-review
time does not include superseded historical reviews or unrecorded effort.
Completion counts require an action ID, completion/verification timestamps in
the reporting window, and a verification evidence ID. The tool validates the
shape/window of these operator attestations; it does not verify external actions.

Operator-only database export reuses existing feedback and AI-ledger tables:

```sh
PYTHONPATH=src python -m benchmarks.daily_value.run pilot-db --org-id UUID \
  --start 2026-10-01T00:00:00Z --end 2026-11-01T00:00:00Z \
  --out /tmp/pilot-report.json
```

Runs in a read-only transaction and filters every query by organization and
window. Whole UTC-day boundaries are required because the on-demand ledger is
daily. Token-equivalent ledger costs use existing configured rates, not vendor
invoices; unknown cost/coverage fields remain unknown. This schema does not
record externally verified action completions, so the database route cannot
invent those counts. No public reporting route or schema migration is added.

## Checks and report regeneration

```sh
PYTHONPATH=src python -m pytest tests/test_daily_value_evaluation.py \
  tests/test_longitudinal_memory_scale.py tests/test_pilot_measurements.py -q

PYTHONPATH=src python -m benchmarks.daily_value.run pilot \
  --out benchmarks/daily_value/results/pilot-example-report-v1.json

PYTHONPATH=src python -m benchmarks.daily_value.run report \
  --out benchmarks/daily_value/RESULTS.md
```

Database-backed tests require the ordinary local test database and migrations.
`provenance-v1.json` records production dependency blob hashes matched against
master, the frozen suite hash, environment scope and verification details.
No production files or shared harness files are changed by this package.
