# Job Matching Redesign — Design

**Date:** 2026-08-09
**Status:** Approved, ready for planning

Replaces the live-fetch + LLM-ranking pipeline with a DB-backed corpus, a shared
taxonomy, and deterministic matching. The LangGraph agent becomes a recruiter-like
conversational surface over that matcher rather than the matcher itself.

---

## Problem

Today's pipeline (`search` → `prefilter` → `rank_jobs` → `select_results`) has three
structural limits that no amount of prompt tuning fixes:

1. **The prefilter is a hard, LLM-free gate on job titles.** A role keyword must
   substring-match the title ([`prefilter.py:63`](../../../apps/api/lewis_api/agent/prefilter.py)).
   "ML engineer" never matches "Applied Scientist." The ranker only ever judges what
   this substring match let through.
2. **Recall is bounded by a per-turn live fetch.** 252 boards, 5s timeout each. A
   board that fails is indistinguishable downstream from one with no matching jobs.
3. **Scoring is an LLM opinion with no audit trail.** `rank_jobs` produces both the
   score and the reason; nothing checks either, and results vary run to run.

Secondary: preferences only ever accumulate (never retract), `extra` is parsed and
never used, and served jobs are excluded permanently regardless of whether the user's
preferences later change.

## Goal

Move the LLM from the middle of the pipeline to its edges. LLM at ingest time (tag
the job), LLM at preference time (understand the user), deterministic set math in
between. This makes matching testable, explainable, and controllable, while keeping
the conversational surface that makes the product feel like working with a recruiter.

---

## Core architecture

Three different things are projected into **one shared taxonomy** by three narrow,
schema-constrained LLM calls. Everything downstream of that projection is plain code.

```
job posting  ──▶ tag_job            ─┐
resume       ──▶ extract_experience ─┼─▶ shared taxonomy ──▶ deterministic matcher
conversation ──▶ parse_prefs        ─┘
```

The taxonomy is the contract. Deterministic matching only works if both sides of every
comparison live in the same vocabulary — if the job side emits `ml_engineering` and the
user side emits `applied_science`, we are back to fuzzy string matching with extra
steps.

### Decisions and rationale

**Normalization is index-side.** Jobs are LLM-tagged into fixed enums once, at ingest.
Query-side expansion (expanding a user's phrasing at search time) was rejected: it makes
match quality depend on a per-user expansion that varies, and it puts LLM cost on the
hot path instead of where the cron worker will absorb it. The accepted cost is that
changing the taxonomy means re-tagging the corpus — mitigated by `taxonomy_version`
(below).

**Facets include a controlled skill vocabulary.** Role family alone cannot distinguish
a Go infrastructure engineer from a React product engineer — both are "software
engineer" — so a resume full of Kubernetes would get no purchase on the match. Skills
are drawn from a fixed list, starting deliberately small (~60–80 values) and growing as
gaps appear. Free-form skill strings were rejected: uncontrolled strings on both sides
is the original failure mode, relocated.

**Unknown facet values always demote-and-label; they never exclude.** This is what makes
an expanded facet list safe. `visa_sponsorship` is stated in a small minority of
postings; a naive hard filter on it would drop most of the corpus for jobs that may well
qualify but did not say so. **Absent is not the same as negative.**

| Job facet value | Preference is hard | Preference is soft |
|---|---|---|
| known, matches | pass, score up | pass, score up |
| known, mismatches | exclude | pass, score down |
| unknown | pass, demote, label | pass, demote |

Because unknowns are handled uniformly, no dense/sparse facet classification is needed —
the danger only ever came from unknowns. Facets can be added freely without the matcher
growing a special case.

**The resume is evidence, never a preference.** It is extracted once at upload into
structured experience and participates in *scoring*. Preferences come exclusively from
conversation. Silently seeding preferences from the resume was rejected because it
breaks career changers: a backend engineer moving into ML would get a system that reads
their resume and confidently serves them more backend jobs. Instead the extraction
*proposes* preferences through `clarify` ("I see six years of backend work — is that the
direction you want, or are you looking to move?"), which is both the recruiter behavior
and the cold-start fix.

**Invariant: experience only ever scores; it never excludes. Preferences are the sole
source of exclusion.** A user with two years of experience who asks for senior roles gets
senior roles, ranked by how well their evidence supports it, with the gap visible rather
than enforced. Today's `filter_by_seniority` stays legitimate because it filters on
*stated* seniority — resume-derived seniority must never reach it.

**Relaxation is consent-gated.** Soft preferences can never cause thin results (they only
move score), so relaxation is exclusively about hard preferences — the things the user
called dealbreakers. Auto-relaxing them, even in a deterministic priority order, would
mean "hard" doesn't mean anything and the user can no longer trust that results respect
what they said. Instead: stream what matched, and in the same turn offer to loosen a
named constraint. Non-blocking, and it is what a good recruiter does when the market is
thin.

**Served-job exclusion is scoped to a preference fingerprint.** A hash of the hard
preferences is stored with each served row. A job stays excluded while those preferences
are materially unchanged; a hard-preference change makes previously-served jobs eligible
again. Permanent exclusion was rejected because a job that becomes a perfect fit after
the user changes their mind would be locked out forever; time decay was rejected because
re-surfacing would be arbitrary rather than caused.

---

## Data model

All Postgres, via Alembic.

### `companies`

`id`, `name`, `source`, `board_token`, `industry`, `size` (nullable), `stage`
(nullable), `last_seen_at`. Company-level facets live here so they are not duplicated
on every posting.

### `jobs`

Keyed on the normalized URL (the existing `job_key`). Carries the raw posting plus its
projection:

```
company_id, source, external_id, url, title,
location_raw, description, posted_at, compensation_raw

role_family, seniority, work_mode,                  -- taxonomy enums, indexed
location_city, location_region, location_country,
employment_type
skill_tags text[]                                   -- GIN indexed, controlled vocabulary
facets jsonb                                        -- sparse long tail: comp, years,
                                                    --   visa, education, clearance, travel
taxonomy_version int
tagged_at timestamptz
first_seen_at, last_seen_at, is_open
```

The enums that drive filtering are real columns because that is what a reader expects to
see; the sparse facets share one `jsonb` column because they are mostly null and the set
will keep growing. `skill_tags` is its own array so overlap is a native set operation.

`taxonomy_version` is what makes the taxonomy's rigidity survivable: adding a role family
or skill bumps the version, and re-tagging becomes `WHERE taxonomy_version < N` — a Batch
API job over stale rows, not a re-ingest.

### `user_profiles` (extended)

- `experience jsonb` — structured resume extraction (titles held, years, skills,
  seniority), plus `experience_extracted_at`.
- `structured_prefs jsonb` — reshaped so each field carries its own strength:

```json
{
  "role_family":  {"values": ["ml_engineering"], "strength": "hard"},
  "locations":    {"values": ["San Francisco"],  "strength": "soft"},
  "work_mode":    {"values": ["remote"],         "strength": "unstated"}
}
```

Three strengths: `hard`, `soft`, `unstated`. `unstated` is required so "the user did not
mention compensation" is distinguishable from "the user does not care about
compensation."

### `served_jobs` (extended)

Adds `prefs_fingerprint text` (hash of hard preferences at serve time) and
`match_record jsonb`.

Match records are persisted here rather than held only in graph state because `explain`
must answer questions about a job on a later turn, and the in-memory checkpointer does
not survive a restart.

---

## The taxonomy module

One version-stamped Python module holding the enums, the skill vocabulary, and the
integer version. It is the input to the tagger's JSON schema, the preference parser's
schema, and the resume extractor's schema — so all three are structurally incapable of
emitting an out-of-vocabulary value.

Facets, by group:

- **Enums:** `role_family` (~40 values), `seniority` (the existing 5-tier ladder plus
  `unknown`), `work_mode` (`onsite` / `hybrid` / `remote` / `unknown`),
  `employment_type`, `industry` (the existing 17-value taxonomy).
- **Controlled vocabulary:** `skill_tags` (~60–80 values at first).
- **Normalized location:** city, region, country.
- **Sparse (in `facets` jsonb):** `comp_min` / `comp_max` / `comp_currency`,
  `years_min` / `years_max`, `visa_sponsorship`, `education`, `clearance`, `travel`.
  "Sparse" here is a *storage* grouping only — these are rarely populated, so they share
  one jsonb column instead of a dozen mostly-null columns. It is **not** a matching
  distinction: the unknown-value rule above applies identically to every facet.
- **Company-level:** `size`, `stage` (columns exist; no data source yet — see Deferred).

---

## The graph

Five branches behind one classification call. The LLM never invents a branch; it picks
from a fixed enum.

```
ingest → classify → route ─┬→ clarify   → end
                           ├→ refine    → end
                           ├→ search    → respond → end
                           ├→ explain   → end
                           └→ converse  → end
```

### `classify` — one LLM call per turn

Returns `{intent, job_ref, prefs_stated, prefs_retracted}`. Merging intent detection and
preference extraction into a single structured call keeps the LLM's role to *observe and
report*; every routing decision stays deterministic and unit-testable, and the clarify
threshold lives in code rather than a prompt. `prefs_retracted` is what makes "actually,
not New York" work — today it silently does nothing.

### Intent enum and routing

| Intent | Routes to | Example |
|---|---|---|
| `state_preferences` | clarify or search | "I want senior backend roles" |
| `request_jobs` | clarify or search | "show me more" |
| `refine_from_example` | refine | "more like the second one" |
| `ask_about_job` | explain | "why this one?" |
| `smalltalk` | converse | greetings, thanks |
| `out_of_scope` | converse | acknowledge, name what it *can* do |

Routing is a plain function over `(intent, completeness_score, pending_offer)`.
Completeness is a weighted count of filled preference facets — deterministic and tunable
without touching a prompt. `pending_offer` is graph state recording that a relaxation
offer is outstanding from the previous turn, so that a bare "yes" or "no" on this turn is
interpretable without another LLM call.

`out_of_scope` is the design's most user-visible failure mode: declining a request the
agent could actually handle reads as broken. The classifier is biased toward the in-scope
intents (`out_of_scope` only when nothing else fits), and the decline always names an
alternative and invites a rephrase.

### `clarify` — fires for four distinct reasons

1. A gating preference field is missing.
2. A stated preference is ambiguous between hard and soft.
3. The resume suggests preferences worth confirming.
4. Results came back thin and it is offering to relax a named constraint.

It will not ask the same question twice, and after two consecutive clarifies it searches
with whatever it has rather than asking a third time. This is what lets clarify fire more
than once without becoming an interrogation.

### `search` — a SQL query, not a fetch

Hard filters in the `WHERE` clause; weighted score computed over facet overlap between
job facets, user preferences, and user experience; then the existing seniority filter and
diversity caps (`select_results.py`) applied to the ordered result.

Emits a **match record** per job: for each facet, whether it matched, mismatched softly,
or was unknown-and-demoted, plus its contribution to the score.

The scoring function's internals are deliberately left open here — this spec fixes where
it sits and what crosses its boundary:

- **In:** job facets (from `jobs`), user preferences with per-field strength, user
  structured experience, and the served-job exclusion set.
- **Out:** an ordered list of `(job, match_record)`.

The specific per-facet weights, and the completeness threshold that gates
clarify-vs-search, are implementation choices rather than spec decisions. The
implementer picks defensible starting values; the golden-file tests pin the resulting
behavior so both can be tuned later against a failing-test signal instead of guesswork.

### `refine` — relevance feedback

The user points at a shown job; the system reads *that job's facets* and derives proposed
preference deltas from them. Same rule as the resume: propose, do not silently apply.
Proposing ends the turn; the user's confirmation is the next turn's
`state_preferences`.

### `respond` and `explain` — narration over match records

`respond` narrates the match records for the current batch. `explain` reads a persisted
match record back on a later turn. In both cases the LLM narrates a record it did not
produce, so the explanation is auditable and the agent cannot claim a fit the matcher did
not find. This is the main quality change from today, where the model produces both the
score and the reason and nothing checks either.

---

## Ingestion and lifecycle

One function, two triggers: `ingest_boards(entries)` does fetch → normalize → upsert by
normalized URL → batch-tag rows whose `taxonomy_version` is stale → sweep-close. The seed
script calls it once; the future cron worker calls the same function on a timer. Nothing
about the call site changes, which is the point.

**Only boards that returned successfully participate in the sweep.** Closure is "not seen
in this sweep," so a board that 500s for an afternoon would otherwise mark its entire job
list closed. The sweep is scoped to boards that actually answered; a failed board leaves
its jobs untouched with a stale `last_seen_at`.

Tagging runs through the **Batch API** (50% off, and this workload is offline and
embarrassingly parallel) and is fail-open: a batch that errors leaves those rows with a
null `taxonomy_version`, so they are not matchable until the next run retries. No partial
state.

### Cost and initial seed scope

Haiku 4.5 is $1/$5 per million tokens. Tagging is roughly 200 input / 80 output tokens
per job, batched ~20 jobs per call. At standard rates that is about $9 for a 15k-job
corpus and about $15 for 25k; the Batch API halves both. Job counts per board are an
estimate and should be measured on the first real fetch. Against a remaining budget of
roughly $18, a full-corpus pass would consume most of it.

**The initial seed is therefore scoped to ~80–100 boards** — on the same estimate, about
$2–3 through the Batch API — with the cron backfilling the rest as budget allows. This is
a knob on corpus size, not an architectural difference; nothing changes when it widens.

**Prompt caching caveat:** the minimum cacheable prefix on Haiku 4.5 is 4,096 tokens, and
the taxonomy block will likely fall under that. Below the minimum, caching silently does
nothing — no error, just `cache_creation_input_tokens: 0`. Verify with
`cache_read_input_tokens` rather than assuming. Batching jobs per call amortizes the
taxonomy prompt either way.

---

## Error handling

| Failure | Behavior |
|---|---|
| Board fetch fails | Board excluded from the sweep; its jobs keep their stale `last_seen_at` and are not closed |
| Tagging batch fails | Rows keep a null `taxonomy_version`; retried on the next run; not matchable meanwhile |
| `classify` LLM call fails | Fall back to the current rule — search if preferences are already sufficient, clarify otherwise. No user-visible error |
| Narration call fails mid-stream | Existing fallback text pattern (chunks may already be visible to the user) |
| Empty result set | Not an error — the thin-results path, which offers to relax a constraint |
| DB unavailable | 500. Nothing clever |

---

## Testing

Deterministic matching is testable in a way LLM ranking is not, and that is designed in
rather than discovered later.

- **Golden-file matcher tests.** A committed fixture corpus of tagged jobs plus a set of
  `(experience, preferences)` cases, asserting exact ordered job IDs. Fixtures are
  generated by the *real* tagger and committed — not hand-authored, which would quietly
  diverge from what the tagger actually emits.
- **Routing-table test** over every `(intent, completeness, pending_offer)` combination.
- **Vocabulary test** asserting every tag in the seed data is in-taxonomy.
- **Unknown-facet rule tests** covering all six cells of the hard/soft × known/unknown
  table.
- **Sweep-closure test** proving a failed board does not close its jobs.
- **Fingerprint test** proving a hard-preference change re-opens previously served jobs
  and a soft-preference change does not.

All LLM calls are mocked. One minimal live smoke run at the end, deliberately small.

---

## What gets deleted

Worth stating explicitly — the net is fewer moving parts, not more:

- `rank.py` — the per-job LLM scoring call goes away entirely.
- `prefilter.py` — replaced by the SQL `WHERE` clause.
- The per-turn board fetch inside `search`.
- `boards.py` moves into the ingestion pipeline (it is no longer on the request path).

`seniority.py` and `select_results.py` survive nearly intact.

---

## Explicitly deferred

Named here so these are decisions rather than oversights:

- **The dismiss signal.** "Shown," "saved," and "shown but ignored" are three different
  signals collapsed into one table. The third is the most informative input available for
  improving matching, but capturing it needs a dismiss action in the UI. Deferred, with
  the intent of driving matching from all three signals later.
- **Postgres checkpointer.** Clarify state still lives in `MemorySaver` and dies on
  restart. Match records are persisted specifically so `explain` does not depend on it.
- **Company `size` / `stage`.** Columns exist; no data source yet.
- **Rate limiting on `/api/chat`.**
- **Deployment blockers** (`$PORT`, migrations on startup, `DATABASE_URL` driver, prod
  env vars) — untouched by this work.
