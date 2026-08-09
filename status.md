# Lewis — Project Status

**As of 2026-08-09** | Repo: https://github.com/briceparrott1/Lewis | Branch: `worktree-job-matching-redesign`

## 🟢 COMPLETE (pending final review + PR) — Job Matching Redesign (18 of 18 tasks)

**Resume point for a fresh session. Read this section first.**

- **Spec:** `docs/superpowers/specs/2026-08-09-job-matching-redesign-design.md` (`c4f4857`)
- **Plan:** `docs/superpowers/plans/2026-08-09-job-matching-redesign.md` (`af76d7c`) — 18 tasks, 4 phases
- **Branch:** `worktree-job-matching-redesign`, working directly in the main
  checkout (not a worktree) — the human partner directed this explicitly.
- **Method:** `superpowers:subagent-driven-development`. Main thread is
  orchestrator-only; sonnet subagents implement and review each task.

### How to resume

1. `git log --oneline main..worktree-job-matching-redesign` — the commits are
   the ground truth for what is done.
2. The SDD ledger is at
   `.superpowers/sdd/2026-08-09-job-matching-redesign/progress.md`. **That
   directory is gitignored** — if it still exists it has the full per-task
   history, review findings, and orchestrator rulings. If it is gone,
   this section plus `git log` is the recovery map.
3. Continue at the first task below without a `complete` marker, using
   `scripts/task-brief` from the subagent-driven-development skill.

### Task status

| # | Task | Status |
|---|------|--------|
| 1 | Taxonomy module | ✅ complete — `e119608`, review clean |
| 2 | Schema: companies, jobs, profile/served columns | ✅ complete — `b618b3f`, migration `781953e7bc0d` |
| 3 | Normalize + repository (upsert, sweep-close) | ✅ complete — `5238350`, 2 findings fixed |
| 4 | LLM tagger | ✅ complete — `92e74eb`, 3 findings fixed over 2 rounds |
| 5 | Ingestion pipeline | ✅ complete — `cd57e56`, review clean |
| 6 | Seed script + golden fixture corpus | ✅ complete — `8cc854f` (**budget spent, see below**) |
| 7 | Preference model + fingerprint | ✅ complete — `060bc3b` |
| 8 | Resume experience extractor | ✅ complete — `c504b61` |
| 9 | Scorer + match records | ✅ complete — `6a3bb7f` |
| 10 | Candidate query | ✅ complete — `9418cb7` (2 Critical-class bugs fixed) |
| 11 | `match()` + golden tests | ✅ complete — `06bae77` |
| 12 | Classify call | ✅ complete — `ae243aa` |
| 13 | Routing function | ✅ complete — `b0ce8c0` |
| 14 | Clarify, four triggers | ✅ complete — `0744b55` |
| 15 | Narrate match records | ✅ complete — `73e0e14` |
| 16 | Rebuild the graph | ✅ complete — `ced702e` (2 Critical fixed) |
| 17 | Wire chat route, delete old pipeline | ✅ complete — `13b82f2` (1 Critical fixed) |
| 18 | Live smoke test | ✅ complete — all 7 steps passed live; found + fixed a Critical in `classify` (`e279582`) |

Suite is at **196 passing** (baseline was 91), black + ruff clean at every commit.

### Standing decisions made this session (do not re-litigate)

1. **Task 4 `apply_tags` keys by `external_id` alone** — a cross-company /
   cross-batch collision bug in the plan's own code. Human partner authorized
   fixing it. Signature is now `apply_tags(session, jobs, tags)` (3-arg,
   batch-scoped) — **Task 5's pipeline must call it that way**, not the
   brief's 2-arg form.
2. **Task 16's `relaxation` clarify trigger is unreachable as planned**
   (`search` sets `pending_offer` → `respond` → END, and `route()` sends any
   turn with `pending_offer` straight to `search`, so the offer is never
   spoken). Human partner authorized wiring it up during Task 16.
3. **Task 18** was to be a hand-off, then superseded: run it, then open a PR
   and stop before merging to main.
4. **Migration `781953e7bc0d`** adds `NOT NULL` jsonb columns using a
   temporary `server_default='{}'::jsonb` that is dropped immediately after —
   required because the dev DB had existing rows. Verified to leave no
   lingering default on either an empty or a populated database.
5. **`ix_jobs_skill_tags` (GIN) exists only in the migration**, not in the ORM
   `__table_args__`. Any future `alembic revision --autogenerate` will propose
   dropping it — edit that out.
6. Ruff `UP017` rejects `timezone.utc`, which the plan's brief code uses
   throughout. Write `datetime.UTC` (same object).

### Task 6 actuals — the corpus and what it cost

The seed ran **once**, `--boards 90`. Real numbers, materially different from
the plan's estimate:

- 90 companies, **5,495 jobs upserted** (~61/board — the plan's ~$2–3 estimate
  assumed far fewer).
- **2,560 jobs tagged (46.6%)**, ~$1.5 spent. The seed's background process was
  killed partway when its subagent returned control — not a code failure.
- **Decision: stopped there deliberately.** Tagging the remaining ~2,935 costs
  ~$1.70 and buys nothing here — untagged rows are invisible to
  `fetch_candidates` (it filters on `taxonomy_version == TAXONOMY_VERSION`).
  Fully resumable at no double cost whenever wanted: `tag_untagged` only
  selects stale rows, so re-running `scripts/seed_jobs.py --boards 90` will not
  re-pay for the 2,560 already tagged.
- Budget remaining: roughly **$16–17** of the original $20.

The committed fixture (`apps/api/tests/fixtures/tagged_jobs.json`) is 60 jobs /
21 companies (max 3 each) / 22 role families, generated by the real tagger and
byte-reproducible from `scripts/dump_fixtures.py`.

**Why the dumper deviates from the plan:** the plan's `ORDER BY url LIMIT 60`
returns 60 jobs from a *single* company, because URL ordering clusters by board
token. With `COMPANY_CAP = 2` in `select_results`, every golden result set would
have capped at 2 jobs regardless of preferences, and Task 11's
`test_company_diversity_cap_still_applies` would have asserted against a corpus
incapable of exercising diversity. The dumper now takes a company-diverse,
deterministic slice.

**The core idea:** move the LLM from the middle of the pipeline to its edges. Three narrow, schema-constrained calls project job postings, the resume, and the conversation into **one shared taxonomy**; everything between those projections is plain Python and SQL. Jobs live in Postgres, tagged once at ingest, instead of being fetched live every turn. Matching becomes deterministic, explainable (every result carries a **match record** the narration must work from), and testable via golden-file tests. The graph gains a closed intent enum with a graceful out-of-scope path, so it behaves like a recruiter without becoming unbounded.

**Start a fresh session for implementation** — read the plan, not this session's history. Five things to watch, all encoded in the plan's task ordering:
1. The taxonomy module is a shared dependency of all three extractors — Task 1, before anything else, never parallelized.
2. All schema changes are Task 2 alone; parallel Alembic revisions produce conflicting chains.
3. Fixtures come from the **real** tagger (Task 6), before the matcher — hand-authored tags drift from what the tagger emits.
4. Every task brief must say "mock the LLM." Only Task 6 (seed) and Task 18 (smoke) may spend budget.
5. `## Task N:` headings are numbered globally 1–18 — required by `task-brief`.

**One known deviation from the spec**, flagged in the plan's self-review: the tagger uses the ordinary Messages API rather than the Batch API. Batching happens per call, which captures most of the saving; moving to `messages.batches` is a change inside `tagger.py` with no caller impact. If budget is tight when Task 6 runs, do that migration first.

**Budget note:** the initial seed is deliberately scoped to ~80–100 boards (~$2–3) rather than all 252, to leave room in the remaining ~$18.

---

## ✅ Job Quality: Ranking Fixes + Seed-List Scaling (PR #3 — merged, `90fba54`)

Built via brainstorm → spec (`docs/superpowers/specs/2026-08-07-job-quality-wants-to-see-design.md`) → plan (`docs/superpowers/plans/2026-08-08-job-quality-ranking.md`, 5 tasks) → subagent-driven implementation → per-task reviews → final whole-branch review (opus) → one fix wave → clean:

1. **Fetch throughput** — `boards.py` concurrency raised 15→40; rate-limited (429) boards now log distinctly instead of looking identical to "0 matching jobs."
2. **Ranking bug fix** — `rank_jobs` used to silently default any candidate the LLM omitted from its response into results with `score=0, reason=""`; those could reach a user's final batch with an empty reason if the eligible pool was thin. Now dropped at the source.
3. **Prefilter robustness** — role-keyword matching now normalizes hyphens/whitespace (`"full stack"` now matches `"Full-Stack Engineer"` and vice versa) — this filter is a hard, unrecoverable gate, so a phrasing mismatch used to silently exclude good jobs.
4. **Industry diversity cap** — extends the existing company/seniority-tier caps (from the prior seniority-diversity PR) with a third axis: a static per-company `industry` tag (fixed 17-value taxonomy, not a live LLM guess) and a matching cap in `select_results.py`, generalizing "diversity" beyond company-only clustering. `industry="unknown"` stays uncapped, same pattern as seniority's "unknown" handling.
5. **Seed list scaled 106 → 252** — live-validated (real HTTP 200 + non-empty job list) against actual Greenhouse/Ashby endpoints, every entry industry-tagged. Honest shortfall from the 300+ aspiration: many well-known companies (Netflix, Shopify, HubSpot, CrowdStrike, HashiCorp, etc.) confirmed not to be on Greenhouse/Ashby at all (404s), not a scripting bug — see `apps/api/scripts/validate_seed_companies.py` (rerunnable) and its report in the PR.

**Verification:** 91/91 backend tests, ruff/black clean. Final whole-branch review caught one integration-level risk invisible to any single task's review: scaling the company pool 2.4x without also scaling `prefilter.py`'s candidate cap (still 50) meant the ranker was effectively only ever seeing an alphabetically-clustered slice of the pool (companies A–C), undercutting both the seed-list expansion and the new industry-diversity cap. Fixed: cap raised to 150, plus the `respond` funnel log now includes candidate count for future diagnosability.

**Deliberately deferred (not in this PR — see design doc's "Explicitly deferred" section and the final review's recommendations)**:
- Prefilter tie-break/backfill logic for thin diversity-capped batches (raising the cap is a mitigation, not a full fix — the underlying alphabetical-tie-break bias and the industry cap's lack of a backfill pass for thin survivor pools are real, named, and better as a focused follow-up with its own tests).
- Full qualification/desire preference field taxonomy from the original brainstorm (beyond role/location/seniority).
- Hard/soft preference ambiguity confirmation node.
- Dedup resurfacing policy (does a shown-but-ignored job ever come back — currently: no, permanent exclusion via `served_keys`).

**A handful of Minor findings were deliberately deferred** (see `.superpowers/sdd/2026-08-08-job-quality-ranking/progress.md` in that worktree for the full ledger before it's deleted): a dead defensive None-check in `boards.py`, missing branch-coverage for two logging paths, a naming-collision note between two same-named-but-different `_normalize()` helpers, YAML quoting-style drift on apostrophe company names, and two defensible-but-arguable industry tags. None block merge.

> **Most of the deferrals above are superseded by the matching redesign** — don't chase them separately. The preference field taxonomy, the hard/soft ambiguity confirmation, and the dedup resurfacing policy are all designed in the 2026-08-09 spec (as the shared taxonomy, the `clarify` strength trigger, and fingerprint-scoped exclusion). The prefilter tie-break/backfill item disappears entirely: `prefilter.py` is deleted in Task 17.

---

## ✅ Previously Complete & Verified

### UI/UX Overhaul (PR #2 — merged)
Navigation (shared `AppLayout`), agent behavior & persistent preferences (`structured_prefs` now survives reload/new-chat), visual theme (Tailwind v4 tokens), real token streaming. Merged into `main`.

### Job Ranking: Seniority + Company Diversity (merged, pre-dates this session)
Seniority hard-exclusion + company-diversity cap in `select_results.py`/`seniority.py`. This PR's Task 4 extends `select_results.py` further (industry cap) rather than duplicating it.

### Langfuse Observability (PR #1 — merged)
Optional retrospective tracing for agent chat sessions. True no-op when unconfigured.

### All 3 Original Implementation Plans Done
- **Plan 1 — Backend Foundation** (auth, profile, jobs, DB, migrations) ✓
- **Plan 2 — Agent Core & Chat** (LangGraph, `/api/chat` SSE, real Haiku ranking) ✓
- **Plan 3 — Frontend** (React SPA: signup, onboarding, streaming chat, saved jobs) ✓

### API Budget Status
- Started with: $20
- Spent through this session (diagnostics, live company-board validation calls, Haiku throughout): not precisely tracked, expected well under $2 total
- Remaining: rough estimate ~$18-19 / $20

---

## 🔴 Known Gaps (Blockers)

### 1. Deployment Blockers (Required Before Railway)
- [ ] **Dockerfile `$PORT`** — hardcoded 8000, Railway injects `$PORT` env var
- [ ] **No migrations on startup** — prod Postgres empty, every request 500s
- [ ] **`DATABASE_URL` driver mismatch** — Railway gives `postgresql://`, async stack needs `postgresql+asyncpg://`
- [ ] **Never built/tested** — Dockerfile written but not executed locally
- [ ] **Prod env vars missing** — JWT_SECRET, ANTHROPIC_API_KEY, COOKIE_SECURE=true

**Effort**: ~1–1.5 hours (code fixes + local `docker build` + verify).

---

## 🟡 Optional (Pre-Public Launch)

- Rate-limit `/api/chat` (budget protection; per-user daily cap)
- Switch checkpointer from `MemorySaver` (in-memory) to Postgres (persistent, multi-instance); pair with a dedicated jobs DB + cron-worker refresh (would also let seed-list growth stop being throughput-bound on live per-turn fetches — explicitly deferred until then, see design doc)
- Prefilter tie-break/backfill follow-up (see above)
- A dedicated preferences/settings page (explicitly out of scope for the UI/UX overhaul — conversational-only was the deliberate design choice)
- Full preference field taxonomy + hard/soft ambiguity confirmation (see design doc — needs its own scoped brainstorm)

---

## 🔧 How to Continue

### In a Fresh Context
1. Read this file
2. Check memory files in `/Users/briceparrott/.claude/projects/-Users-briceparrott-coding-projects-Lewis/memory/`
3. Read `docs/superpowers/plans/2026-08-09-job-matching-redesign.md` — this is the active work, and the plan is self-contained. Read the spec only if a task's rationale is unclear.
4. Start a worktree (`superpowers:using-git-worktrees`), then run `superpowers:subagent-driven-development` from Task 1. The main thread stays orchestrator-only per `CLAUDE.md`: review each diff, dispatch the next task, keep this file current.

### If You Hit Issues
- **Tests fail?** — Run `cd apps/api && uv run pytest -q` (auto-creates test DB).
- **Can't deploy?** — Dockerfile blockers (above) are the likely culprit.
- **Seed list needs re-validation later** (dead tokens accumulate over time) — rerun `cd apps/api && uv run python scripts/validate_seed_companies.py`.

---

## 📊 Current Metrics

| Metric | Value |
|--------|-------|
| **Backend tests** | 91/91 passing, ruff/black clean |
| **Seed companies** | 252 (live-validated, industry-tagged), up from 106 |
| **Fetch concurrency** | 40 (was 15) — removed from the request path by the redesign |
| **API budget remaining** | ~$18-19 / $20 (rough); redesign seed budgeted at ~$2-3 |
| **Active work** | Matching redesign: spec + 18-task plan committed, 0/18 implemented |

---

## 📝 Notes

- **Simplicity wins**: All code written for readability, not cleverness. Haiku is default LLM (cost-conscious).
- **Memory persists**: Check `memory/` folder for [[lewis-project]] and [[simplicity-and-cost-preferences]] context.
- **This session's job-quality work**: brainstormed to a paused DRAFT spec pending the UI/UX overhaul; on "merge is in," given full autonomy ("proceed all the way from scoping to implementation without pausing, only pause before merging to main") — resumed the design (updating it with post-merge findings), wrote the plan, ran `superpowers:subagent-driven-development` through all 5 tasks plus a final whole-branch review and fix wave, entirely without interim check-ins, per that instruction.
- **A sandbox boundary was hit**: this worktree-isolated session could not run git operations against the shared main checkout (`/Users/briceparrott/coding/projects/Lewis`) — by design. A stale, superseded draft of the design spec and an uncommitted `status.md` edit from earlier in the session were left behind there, harmlessly (never committed). Safe to `git checkout -- status.md` and delete the stray spec file in the main checkout if you want it clean, or just ignore it.

---

**Last updated**: 2026-08-09
**Ready for**: Implementation of the matching redesign, starting at Task 1 in a fresh session.
