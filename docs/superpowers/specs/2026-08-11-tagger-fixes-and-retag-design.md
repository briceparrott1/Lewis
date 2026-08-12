# Tagger Fixes and Full Re-tag — Design

**Date:** 2026-08-11
**Status:** Approved
**Depends on:** PR #10 (`fix(matcher): require hard preferences to be positively matched`)

## Problem

`fetch_candidates` now requires a hard preference to be positively matched, so
any facet the tagger failed to populate removes a job from every search that
constrains it. That made the tagger's output quality load-bearing in a way it
was not before.

The tagger's real output quality, measured from
`apps/api/tests/fixtures/tagged_jobs.json` (60 jobs produced by the live tagger
against the real corpus):

| Facet | Missing / `unknown` | Scoring weight |
|---|---|---|
| `role_family` | 1.7% | 5.0 |
| `employment_type` | 3.3% | — |
| `seniority` | 23.3% | 1.5 |
| `work_mode` | **43.3%** | 2.0 |
| `skill_tags` (empty) | **75.0%** | 2.0 |
| `location_country` | **81.7%** | — |
| `location_city` | **88.3%** | 2.5 |
| `location_region` | **95.0%** | — |
| `facets` (comp/years/visa) | **100%** | — |

The 88.3% city figure independently corroborates the 85.7% recorded in
`status.md` from the real corpus.

Four findings explain most of it. Each is traceable to code, not inferred.

### 1. The tagger is asked for compensation but never shown it

`_SPARSE_FIELDS` requests `comp_min`, `comp_max`, `years_min`, `years_max`,
`visa_sponsorship`, and `job_facet_schema()` declares all five. But
`build_batch_prompt` sends exactly four keys — `external_id`, `title`,
`location`, `description` — and `compensation_raw` appears nowhere in
`tagger.py`. Meanwhile the Ashby fetcher explicitly requests
`?includeCompensation=true` and `posting_to_row` writes `comp.summary` to the
column.

We pay to fetch compensation, store it, and then ask the model to extract
compensation from a payload that does not contain it. `facets` is `{}` on 60 of
60 fixture jobs — exactly what that predicts.

### 2. Location fields are optional in the schema and unvalidated in `_clean`

`job_facet_schema()`'s `required` list omits all three location fields, which
are typed `["string", "null"]`. Every other facet is either required with an
explicit `"unknown"` enum member or filtered against a vocabulary. Location is
the one facet the model can silently omit — and `_SYSTEM` encourages exactly
that: *"Use 'unknown' when the posting gives no clear signal — never guess."*
There is no `"unknown"` to use, so omission is the only way to comply.

`_clean` compounds it. Compare its three branches:

```python
out[field] = value if value in allowed else "unknown"       # enums: coerced
out["skill_tags"] = [s for s in skill_tags if s in SKILLS]  # skills: filtered
out[field] = tag.get(field)                                 # location: raw
```

No type check, no strip, no normalization. Two consequences, both observed:
the fixture contains region as both `'CA'` and `'California'`, and a
non-string value would not raise in `_clean` (whose docstring promises that
cleaning happens before mutation) but at `commit()`, rolling back all 20 jobs
in the batch.

### 3. Descriptions are truncated three times over

The fetchers cap at 2,000 chars before storing; `posting_to_row` caps at 4,000
(a no-op); `build_batch_prompt` slices to **600**. The tagger sees 600 chars of
a posting that may run 15,000. Compensation, visa, and years-of-experience
language typically appears late in a posting, so this compounds finding 1 for
the 178 Greenhouse boards where the Greenhouse fetcher hardcodes
`compensation=None` and comp exists only in description text.

### 4. No spend cap and no failure count

`tag_untagged` accepts a `limit`, but `ingest_boards` never passes one and
`seed_jobs.py` exposes no flag. A run either processes everything pending or
gets Ctrl-C'd. `IngestReport` has `jobs_tagged` but no failure counter, and both
failure paths `continue` after a `logger.warning` — so the printed report cannot
distinguish *"tagged everything"* from *"tagged what didn't fail."* With the
corpus sitting at 46.6%, that ambiguity is not hypothetical.

### Checked and explicitly not a finding

`_batch_pending_ids` only inspects `batches[-1]`, so an `external_id` collision
strands a partially-full batch and starts a new one — more LLM calls than
strictly necessary. Measured: **0 duplicate external_ids across 60 jobs from 21
companies.** No evidence it costs anything in practice. Not changed.

## Design

### A. Tagger prompt and schema

`build_batch_prompt` adds `compensation_raw` and stops truncating descriptions.

`job_facet_schema()` moves `location_city`, `location_region`, and
`location_country` into `required`, keeping their `["string", "null"]` type so
that "the posting genuinely didn't say" remains expressible as an explicit
`null` rather than an omission the model defaults into.

`_clean` gains a location branch matching the rigor of the other two: reject
non-strings (closing the batch-loss path in finding 2), strip whitespace,
preserve the model's casing. Casing is preserved deliberately — `_verdict` and
the SQL prefilter both case-fold, so stored case affects only what the SPA
renders.

### B. Location standardization across both LLM calls

`locations` is the only facet that is free text on both sides. Every other
facet is clamped to a shared vocabulary, which is what makes `_verdict`'s
case-folded equality safe for them. Rather than introduce an alias map, both
sides are constrained at generation time by one shared constant —
`taxonomy.LOCATION_FORMAT` — imported by `tagger._SYSTEM` and `classify`'s
system prompt, so the two cannot drift the way `'CA'` and `'California'`
already drifted inside the tagger's own output.

The rule pins the format rather than gesturing at it:

- Full English name, no abbreviations
- No state or country suffix on the city
- `New York`, not `NYC` or `New York City`
- `San Francisco`, not `SF`
- `California`, not `CA`
- `United States`, not `US` or `USA`

**This is prompt-level agreement, not enforced vocabulary** — weaker than what
the other five facets get, with no validator behind it. Accepted deliberately:
ship it, then measure (section F). A normalization layer stays available as a
follow-up if the measurement shows the prompt rule is not holding.

### C. Fetcher and storage caps

The 2,000-char caps in `greenhouse.py` and `ashby.py` are raised to **8,000**,
and `posting_to_row`'s 4,000 to match. A log line fires when the cap binds, so
truncation is visible rather than silent.

8,000 rather than unbounded: a pathological posting should not be able to blow
up both a DB row and a batch's token budget. 8,000 chars is roughly 2,000
tokens, so a 20-job batch stays near 40K tokens against Haiku 4.5's 200K
window.

### D. Message Batches for tagging

`tag_untagged` moves from a synchronous per-batch loop to submit → poll →
collect:

1. Build the same `_batch_pending_ids` batches (unchanged).
2. Submit all of them as one Message Batch, `custom_id` keyed to the batch index.
3. Poll `processing_status` until `ended`.
4. Apply results by `custom_id`; `errored` / `expired` results leave those rows
   stale for the next run, preserving today's fail-open behavior.

This needs a `structured_batch` method on the LLM interface alongside
`structured`; the test mock implements both. `IngestReport` gains
`jobs_tag_failed`, and `seed_jobs.py` gains `--max-tag` wired through
`ingest_boards` to `tag_untagged`'s existing `limit` parameter.

Batches are 50% off all tokens with results typically inside an hour, and
tagging is a background job with no latency requirement.

### E. Taxonomy version bump

`TAXONOMY_VERSION` goes `1 → 2`. `fetch_candidates` keeps its `==` comparison
unchanged — it is what stops facets tagged under the old taxonomy from being
matched against the new one.

**Consequence, accepted:** every existing row fails that check the moment the
constant ships, so search returns zero results until the re-tag completes. The
site has no users; a maintenance window of a few hours is fine, and it is
cheaper than carrying a second version constant for the life of the project.

### F. Verification, in order

1. `count_tokens()` on one real 20-job batch of full descriptions. Free, and
   turns the cost estimate into a measured number before any spend.
2. Tag ~200 jobs via `--max-tag 200`.
3. Measure NULL rates against the baseline in the table above — specifically
   `location_city` (88.3%), `work_mode` (43.3%), `skill_tags` (75.0%), and
   `facets` (100%). Also spot-check that `location_region` values follow
   `LOCATION_FORMAT` (`California`, not `CA`).
4. Only then commit the remaining budget to the full run.

`apps/api/tests/fixtures/tagged_jobs.json` carries `taxonomy_version`, so it
must be regenerated via `scripts/dump_fixtures.py` after the re-tag or the
golden tests fail.

### G. Cost model

Tagger model is `claude-haiku-4-5-20251001` (`config.py:45`) — $1/M input,
$5/M output, 200K context.

| | Per-batch input | Full 255-board run |
|---|---|---|
| Today (600-char slice) | ~3K tokens | ~$9 |
| Full descriptions | ~30–40K tokens | ~$20–30 |
| Full descriptions + Batches | same | **~$10–15** |

Output tokens are unchanged throughout and dominate at $5/M, which is why a
~10× rise in input tokens lands nearer 2–3× on the total. Budget remaining is
~$15–16.

**Prompt caching does not apply** and should not be attempted: the system
prompt is ~50 tokens against Haiku 4.5's 4,096-token minimum cacheable prefix,
so a `cache_control` marker would silently do nothing.

## Sequencing

The order matters, because `fetch_candidates` gates on
`taxonomy_version == TAXONOMY_VERSION` and a bump invalidates the whole tagged
corpus:

1. Fetch all 252 boards with `--dry-run` (free) — gets every posting's row into
   Postgres at the new 8,000-char cap. 162 of the 252 boards have never been
   fetched at all.
2. Ship the tagger fixes.
3. Bump `TAXONOMY_VERSION`.
4. Tag once, against the fixed tagger.

Doing the tagging before the fixes would pay the full bill twice.

## Explicitly out of scope

- **Deterministic location parsing.** Considered and rejected in favor of LLM
  extraction with a shared format rule (section B).
- **A canonical alias map / normalization layer.** Superseded by section B;
  revisit only if measurement shows the prompt rule failing.
- **Promoting `facets` (comp/years/visa) into matched columns.** They are
  populated by this work but remain unmatched, as today.
- **`_batch_pending_ids` batching efficiency.** Measured as a non-issue above.
- **Serving a version floor (`>=`) to avoid the outage.** Rejected — the site
  has no users and the second constant is not worth its ongoing cost.
