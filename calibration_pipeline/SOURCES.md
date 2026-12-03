# Calibration Pipeline — Source Registry & Deferred Work

## Weekly source discovery (automated, informational only)

`calibration_pipeline/discovery.py` + `candidates.py` run a weekly job
(`python -m calibration_pipeline.cli discover-sources`, intended to be triggered by an OS-level
scheduler — see README.md's Calibration pipeline section for the exact `schtasks`/cron commands)
that queries a few **official, structured APIs** (GitHub Search API, HuggingFace Hub API, Zenodo
REST API — never freeform web scraping) for datasets whose own metadata mentions
waterfall/agile/hybrid PM keywords, and logs anything found into
`calibration_pipeline/discovered_candidates.json` (gitignored — generated, regenerable, not a
source of truth).

**This mechanism never writes to `SOURCE_REGISTRY` below, never fetches a candidate's actual data
content, and never sets any `license_status`.** A `declared_license`/`likely_permissive` field on
each candidate is a pre-filter on the external API's own self-reported metadata only — never a
legal determination. A human should periodically look at `discovered_candidates.json` and, for
anything promising, manually run it through the same 4-checkbox unblock process below (starting
with adding a real `SourceSpec` row to `manifest.py`) — exactly the process `jira_antony_jr` and
`hf_pm_llm_dataset` already went through. This preserves doc 08's hard rule ("default to
`needs_review` and block ingestion until a human confirms terms") even though discovery itself now
runs unattended.

This mirrors `manifest.py::SOURCE_REGISTRY` (kept in sync by `tests/test_calibration_manifest.py`'s
drift-guard test). Every real source below is **not yet fetchable** — `sources/registry.py`'s
`FETCHER_FACTORIES` has no entry for any `fetcher_type` except `"fake"`, so
`get_fetcher(spec)` raises `NotImplementedError` for all of them today. This is deliberate, not an
oversight: see `calibration_pipeline`'s module docs and the Phase 12 plan section for why.

To unblock a source, all four boxes below need to be checked, in order:

- [ ] **User has explicitly authorized this specific download in chat** (per this assistant's own
  safety rules — downloading files from external sources needs per-instance permission, it isn't a
  standing authorization).
- [ ] **A human has actually confirmed this source's license terms** and updated its
  `license_status` in `manifest.py` accordingly (a reviewable git diff — not a runtime flag, not an
  LLM's own assessment of "this looks fine").
- [ ] **A real fetcher is implemented** under `calibration_pipeline/sources/` (e.g. `hf_fetcher.py`,
  `git_fetcher.py`, `pdf_fetcher.py`) implementing the `SourceFetcher` protocol from `sources/base.py`.
- [ ] **Registered** in `sources/registry.py::FETCHER_FACTORIES` under its `fetcher_type` key.

| Source | Access method | Contents | License status | Use | Status |
|---|---|---|---|---|---|
| `hf_pm_llm_dataset` | `http_download` | HF `ai-in-projectmanagement/ProjectManagementLLM_dataset` — synthetic EVM metrics, 2 projects/10 tasks (12 rows total) | `reviewed_approved` — see review record below | Low priority — confirmed MIT and reviewed, but very small standalone value and a different shape (EVM variance, not issues) | **Done** — fetched (single small CSV via direct HTTP), normalized/sampled to a fixture + calibration report. **Real limitation found**: this is EVM variance data, not issue-tracker data — no created/resolved/reopen/comments/links concept exists in the source at all; the report's "Data limitations" section flags this. |
| `jira_antony_jr` | `http_download` | `antony-jr/jira-dataset` (GitHub) — Apache/Spring/JBoss/CodeHaus Jira export, one CSV release asset (~787 MB, ~700K rows) | `reviewed_approved` — see review record below | Risk Agent rubric calibration (reopen rates, dependency delay patterns) | **Done** — fetched, reservoir-sampled to 50,000 rows, normalized/redacted/sampled to a 150-issue versioned fixture (`tests/fixtures/calibration/jira_antony_jr.json`) + a calibration report. **Real limitation found**: this release asset has no reopen-history, comments, or issue-links columns at all — only resolved%/cycle-time/type/priority stats are real for this source; the report's "Data limitations" section flags this so a reviewer doesn't misread the zeros as findings. |
| `montgomery_16org_jira` | `artifact_link` | Montgomery et al. 16-org Jira dataset (MSR 2022 paper artifact) — 2.7M issues, 32M changes, 9M comments, 1M issue links | `needs_review` — academic artifact, confirm redistribution/research-use terms in the paper itself | Risk Agent rubric calibration, Status Agent narrative-language examples | Deferred — none of the 4 boxes checked. **Note**: this is a very large dataset; the download-permission conversation with the user should flag size/storage before proceeding. |
| `tawosi_effort_estimation` | `artifact_link` | Tawosi et al. effort-estimation Jira corpus — ~500K issues, 44 open-source agile projects | `needs_review` | Effort-estimation calibration for Backlog/BA Agent's t-shirt sizing | Deferred — none of the 4 boxes checked |
| `satd_issue_tracker` | `git_clone` | Self-Admitted Technical Debt dataset (`yikun-li/satd-issue-tracker-data`) — labeled technical-debt language (Camel, Chromium, Gerrit, Hadoop, HBase, Impala, Thrift) | `needs_review` — check repo LICENSE | Risk Agent technical-debt language detector | Deferred — none of the 4 boxes checked |
| `gao_reports` | `pdf_fetch` | GAO reports (files.gao.gov) — federal IT project failure case studies, narrative not structured data | `public_domain` — explicit U.S. government work | Qualitative rubric calibration only — not for direct text reuse in customer-facing output | Deferred — license already `public_domain`, but download permission + fetcher still needed |
| `standish_chaos` | `cite_only` | Standish Group CHAOS figures — aggregate % overrun stats, secondary citations only | `cite_only` — underlying report is proprietary | Reference stats for "what counts as alarming" thresholds | **Never fetched as raw data.** A human transcribes the cited figures directly into a calibration report by hand; `check_fetchable` in `license_gate.py` rejects this source before any fetch attempt, by design. |
| `fake_source` | `fake` | Synthetic in-repo issue-tracker fixture | `public_domain` | Pipeline self-test / CI | **Done** — not a real dataset, exists purely to prove the pipeline end-to-end. |

## Review record: `jira_antony_jr` (2026-09-01)

- **Reviewed by**: the user, in chat, after Claude's research (not Claude's own unilateral
  determination — per this doc's own hard rule).
- **Findings**: a real `LICENSE` file exists at the repo root, verified by fetching the raw file
  directly — content confirmed to start `"Apache License / Version 2.0, January 2004"`. The
  README doesn't explicitly state the license covers the data files (vs. just repo code), but the
  repo's only substantive content *is* the dataset, GitHub's own license detector labels the whole
  repository Apache-2.0, and no competing/conflicting notice exists anywhere restricting the data
  differently.
- **Decision**: approved for internal derivative/statistical use (sampled, redacted fixtures for
  calibration — not redistribution of the raw dataset). `license_status` set to
  `reviewed_approved` (a new status, distinct from `public_domain`, added specifically for this
  case — Apache-2.0 content is copyrighted-but-permissively-licensed, not public domain in the
  legal sense).
- **Attribution** (include if this calibration report or derived fixtures are ever shared
  externally): Ortu, Marco; Destefanis, Giuseppe; Murgia, Alessandro; Marchesi, Michele; Tonelli,
  Roberto; Adams, Bram. Submitted to PROMISE '15. Dataset extracted from the Jira ITS of the
  Apache Software Foundation, Spring, JBoss, and CodeHaus communities.
- **Actual asset fetched**: `jira_issues.csv` (~787 MB) from
  `https://github.com/antony-jr/jira-dataset/releases/download/v1/jira_issues.csv`.

## Review record: `hf_pm_llm_dataset` (2026-09-01)

- **Reviewed by**: the user, in chat, after Claude's research (not Claude's own unilateral
  determination — per this doc's own hard rule), as part of the same "grab anything you can that's
  clean and low-risk" pass that covered `montgomery_16org_jira`/`tawosi_effort_estimation`/
  `satd_issue_tracker` (all held back, see their rows above).
- **Findings**: the dataset card's raw README frontmatter (fetched directly, not the rendered HF
  page) confirms `license: mit`, plus an explicit statement in the card body that the data is
  synthetic (LLM-generated) with no usage restrictions. No LICENSE file exists in the dataset repo
  itself, but HF's dataset-card `license:` YAML field is the canonical place this is declared for a
  HF-hosted dataset, and there is no competing/conflicting statement anywhere.
- **Decision**: approved for direct use (not just derivative/statistical use — the data is
  synthetic, so there's no third-party privacy/attribution concern the way there is for the real
  Jira export). `license_status` set to `reviewed_approved` (MIT is copyrighted-but-permissively-
  licensed, same category as `jira_antony_jr`'s Apache-2.0, not `public_domain`).
- **Actual asset fetched**: `projectmanagementllm_dataset.csv` (12 rows) from
  `https://huggingface.co/datasets/ai-in-projectmanagement/ProjectManagementLLM_dataset/resolve/main/projectmanagementllm_dataset.csv`,
  via direct HTTP (no `huggingface_hub` dependency needed for one small CSV).
- **Real limitation**: this is EVM (earned value management) cost/schedule variance data per task,
  not issue-tracker data — there's no `created_at`/`resolved_at`/`reopened_count`/`comments`/
  `linked_issues` concept in the source at all. `normalize.py`'s `normalize_hf_pm_llm_issue`
  synthesizes `issue_id` from `project_id+project+task` (not a real external identifier) and
  documents every defaulted field. The dataset's actual subject matter (CV/SV figures) isn't part
  of the common schema and doesn't appear in the normalized fixture.
