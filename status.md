# Lewis — Project Status

**As of 2026-08-11** | Repo: https://github.com/briceparrott1/Lewis | Branch: `main`

## 🟡 Tagger fixes — merged pending; the re-tag is NOT done

`fix/tagger-and-retag` fixes the job tagger. **Nothing changes for users until
the ops runbook runs** — the corpus is still tagged by the old tagger.

- **Spec:** `docs/superpowers/specs/2026-08-11-tagger-fixes-and-retag-design.md`
- **Plan:** `docs/superpowers/plans/2026-08-11-tagger-fixes-and-retag.md` (8 tasks; 1–7 shipped, **Task 8 blocked on the re-tag**)
- **Method:** `superpowers:subagent-driven-development` — fresh subagent per task,
  per-task review, one whole-branch review on Opus, one fix wave.

### What was actually broken

Measured from the golden fixture (60 real tagger outputs), not inferred:
`facets` (comp/years/visa) empty on **100%**, `location_city` null **88.3%**,
`skill_tags` empty **75%**, `work_mode` unknown **43.3%**. Causes:

1. The schema asked for compensation and the Ashby fetcher paid to fetch it —
   but `build_batch_prompt` never sent `compensation_raw`. Hence 100%.
2. Location fields were optional in the schema *and* unvalidated in `_clean`,
   while `_SYSTEM` said "never guess" — omission was the only way to comply.
3. Descriptions were truncated three times over: 2,000 in each fetcher, 4,000
   in `posting_to_row`, 600 in the prompt. Comp/visa/years sit late in a posting.
4. No spend cap and no failure counter, so a run couldn't be sampled and the
   report couldn't tell "tagged everything" from "tagged what didn't fail."

### Decisions worth not re-litigating

1. **Location is LLM-extracted, not deterministically parsed.** Both extractors
   are pinned to one shared `taxonomy.LOCATION_FORMAT` string instead of an
   alias map. Weaker than a shared vocabulary and deliberately so — measure
   first (runbook step 5), add a normalizer only if the prompt rule doesn't hold.
2. **The 8,000-char cap lives ONLY in `posting_to_row`.** It was originally in
   the fetchers too; that made the truncation warning unreachable, since the
   fetchers had already clipped to exactly the cap. Also removed the
   `agent/sources → jobs_db` import.
3. **Tagging goes through the Message Batches API** — 50% off, and it is what
   makes full descriptions affordable (~$10–15 instead of ~$20–30).
4. **`TAXONOMY_VERSION` is still 1.** It cannot be bumped until the corpus is
   re-tagged: `test_fixture_corpus.py` asserts the fixture and the constant
   agree, and `dump_fixtures.py` reads from a live DB. Task 8 is that PR.
5. **Accepted outage.** Bumping the version makes `fetch_candidates` return
   nothing until the re-tag completes. Fine — no users.
6. **`work_mode` has no direct fix here.** It improves only via the longer
   description, so expect it to move least. `facets` is the sharp gate.

### The re-tag has NOT run — read the runbook before spending

The plan's Ops Runbook is the sequence, against the Railway production DB.
Two things there will cost real money if skipped: step 6 needs the local
uncommitted `TAXONOMY_VERSION = 2` applied (otherwise every row is stamped v1
and the budget is spent twice), and step 6 must be run as a `--max-tag 4000`
loop (one submission would carry ~140 MB against a 256 MB ceiling).

**162 of the 252 seed boards have never been fetched** — the original seed ran
`--boards 90`. Fetching is free.

---

## 🚀 Lewis is DEPLOYED — https://talkwithlewis.com

SPA on Vercel at the apex (`www` 307s to it); API on Railway at
`api.talkwithlewis.com`; managed Postgres on Railway's private network. Two origins,
one registrable domain, so they are cross-origin but **same-site** and the existing
`SameSite=Lax` cookie auth survives untouched.

- **Spec:** `docs/superpowers/specs/2026-08-10-deploy-and-cicd-design.md`
- **Plan:** `docs/superpowers/plans/2026-08-10-deploy-and-cicd.md` (14 tasks, 4 phases)
- **Merged:** PR #5 (CI), PR #6 (backend), PR #7 (frontend). Code phases 1–3 complete.

Verified from outside: `/api/health` 200; SPA 200; CORS preflight from
`https://talkwithlewis.com` returns `allow-origin` + `allow-credentials`, and a
disallowed origin gets 400 with **no** `allow-origin`; the built SPA bundle targets
`https://api.talkwithlewis.com`.

**Not yet verified (needs a browser):** signup/login cookie round-trip, and that
`/api/chat` streams incrementally rather than arriving in one lump. The SSE check is the
one not to skip — buffered streaming passes every test and only manifests in a browser.

### CI now gates `main`

`.github/workflows/ci.yml` — three parallel jobs (`api`, `web`, `docker`) on every PR.
The `api` job runs pytest against a `postgres:16` service container, then
`alembic upgrade head` + `alembic check`, which is what stops model/migration drift from
shipping green. The `docker` job builds **and boots** the image; build alone could not
catch the `IndexError` that crash-looped the first real deploy.

### Deploy gotchas worth not rediscovering

1. **`.env.example` is not a deployment checklist.** Railway prefills its variable editor
   from it, and its `DATABASE_URL` points at `db:5432` — the docker-compose service name.
   Pasted as-is it produces `socket.gaierror: Name or service not known` from the
   container. Reference `${{Postgres.DATABASE_URL}}` instead; a pasted literal also goes
   stale when Railway rotates credentials.
2. **Railway's pre-deploy command must be `/app/.venv/bin/alembic upgrade head`**, not
   `uv run alembic …`. `uv run` re-syncs with default groups on every invocation, undoing
   the image's `--no-dev`, reinstalling ruff/black at container start, and making boot
   depend on PyPI.
3. **`PORT=8000` is pinned on both sides** — the variable and the domain's target port —
   because Railway routes to a target configured separately from what the container
   listens on, and a mismatch looks exactly like a crash.
4. **Cloudflare records must be DNS-only (grey cloud).** Proxying blocks Railway's domain
   verification, and it would buffer the SSE stream.
5. **Apex is primary; `www` redirects to it.** Reversed, the browser sits on `www`, sends
   that as its `Origin`, and `CORS_ORIGINS` rejects every request.
6. **The API must run exactly one replica** — the LangGraph agent uses in-process
   `MemorySaver`, so a second replica silently loses clarify state and every deploy drops
   in-flight conversations.

### Follow-ons, in rough priority order

- **`MemorySaver` → `AsyncPostgresSaver`.** The real prerequisite for scaling out;
  `langgraph-checkpoint-postgres` is already a dependency.
- **Rotate the Postgres password** (it was disclosed in a chat transcript) and switch the
  API's `DATABASE_URL` to the `${{Postgres.DATABASE_URL}}` reference so rotation stops
  breaking deploys.
- **Guard against an unset `VITE_API_URL` at build time.** If it were ever missing,
  `/api/*` would fall through the SPA rewrite and return `index.html` with a 200.
- Corpus maintenance worker (Railway Cron, not a queue — the work is clock-triggered).
- Split `identity` / `corpus` Postgres schemas; HS256 → RS256/EdDSA.
- `.env.example` should mark `DATABASE_URL` local-only.

---

## 🟢 Job Matching Redesign — COMPLETE, merged

All 18 tasks implemented, reviewed, and verified. **The only remaining step is
merging the PR into `main`.**

- **Spec:** `docs/superpowers/specs/2026-08-09-job-matching-redesign-design.md`
- **Plan:** `docs/superpowers/plans/2026-08-09-job-matching-redesign.md` (18 tasks, 4 phases)
- **Method:** `superpowers:subagent-driven-development` — a fresh subagent per
  task, a scoped review after each, then a whole-branch review on Opus and one
  fix wave.

**Verification:** 221 backend tests (from a 91-test baseline), 39 frontend
tests, `black` + `ruff` clean, `tsc --noEmit` clean, migrations at
`a1b7c4e90f21`. A live end-to-end smoke test passed all seven steps against the
real corpus.

### What shipped

Jobs now live in Postgres, tagged once at ingest, instead of being fetched live
every turn. Three narrow schema-constrained LLM calls project **job postings**,
the **resume**, and the **conversation** into one shared taxonomy; everything
between those projections is plain Python and SQL. Matching is deterministic and
explainable — every result carries a **match record**, and the narration may only
say what that record supports, so an explanation cannot claim a fit the matcher
didn't find. The graph classifies each turn into a closed intent enum with a
graceful out-of-scope path.

Deleted: `agent/rank.py`, `agent/prefilter.py`, `agent/prefs.py`.

### Corpus and budget

The seed ran **once** at `--boards 90`: 90 companies, **5,495 jobs upserted**,
**2,560 tagged (46.6%)**, ~$1.5 spent — the plan's ~$2–3 estimate assumed far
fewer jobs per board. Tagging stopped deliberately at 46.6%: untagged rows are
invisible to `fetch_candidates` (it filters on `taxonomy_version`), and
`tag_untagged` only selects stale rows, so re-running
`scripts/seed_jobs.py --boards 90` finishes the rest without re-paying for the
2,560 already done. **Budget remaining: roughly $15–16 of the original $20.**

The committed golden fixture (`apps/api/tests/fixtures/tagged_jobs.json`) is 60
jobs / 21 companies / 22 role families, generated by the real tagger and
byte-reproducible from `scripts/dump_fixtures.py`.

### Decisions worth not re-litigating

1. **The fixture dumper deviates from the plan.** The plan's `ORDER BY url
   LIMIT 60` returns 60 jobs from a *single* company (URL ordering clusters by
   board token). With `COMPANY_CAP = 2`, every golden result set would have
   capped at 2 regardless of preferences, and the diversity test would have run
   against a corpus incapable of exercising diversity. The dumper now takes a
   company-diverse deterministic slice.
2. **`apply_tags` is batch-scoped** (`apply_tags(session, jobs, tags)`). The
   plan keyed tags by `external_id` alone, which is unique only per board — one
   company's facets could land on another's job.
3. **A hard preference must be positively matched; the SQL prefilter
   case-folds and mirrors that.** Originally unknown facets never excluded, and
   the prefilter OR-ed in `NULL`/`"unknown"` to match. That rule is now
   inverted everywhere: "hard" means "there is no situation in which I would
   take a job that doesn't meet this", so an unproven facet fails exactly as a
   mismatch does, in both `passes_hard()` and the SQL. Soft preferences are
   unchanged — they only ever move the score. The known cost: 85.7% of tagged
   jobs have `location_city IS NULL`, so a hard location preference is
   genuinely narrow until the **ingest tagger** populates that column — which
   is the follow-up, rather than softening the rule with per-facet exceptions.
   Case-folding (`func.lower`) is still applied so SQL and Python can't drift.
4. **The relaxation offer is wired up** (`respond → clarify` when results are
   thin), and each hard constraint is offered **at most once** — the first
   wiring looped forever when declined.
5. **`classify`'s JSON Schema constrains the taxonomy enums.** It previously
   allowed free-form strings, so a real model emitting `"backend engineering"`
   (space, not underscore) had its `role_family` silently dropped — the
   highest-weighted facet in the system. Found only by the live smoke test.
6. **Migration `781953e7bc0d`** adds `NOT NULL` jsonb columns via a temporary
   `server_default` that is dropped immediately after.
7. Ruff `UP017` rejects `timezone.utc` — write `datetime.UTC`.

### Follow-ups (none block merge)

- **🟡 `location_city` — tagger half DONE, re-tag pending.** The two defects
  (tagger never populated it; no normalization, so `"NYC"` read as a mismatch
  against `"New York City"`) are fixed in code on `fix/tagger-and-retag`.
  Resolved *not* with an alias map but by constraining both LLM extractors at
  the prompt from one shared `taxonomy.LOCATION_FORMAT`, plus making the three
  location fields `required` in the tagger's schema and validating them in
  `_clean`. **No corpus benefit until the re-tag runs** — see the section below.
- **Delete `seniority.filter_by_seniority`** — now a provable no-op (0 removals
  across all 25 hard level-combinations; stubbing it to identity changed 0/25
  outputs), because `passes_hard` already uses exact case-folded equality. It is
  misleading dead code: a reader infers hard seniority is tier-aware when it is
  exact-match.
- **`tests/conftest.py` has a shared-database race** — per-test
  `create_all`/`drop_all` against one physical `lewis_test` DB, so concurrent
  runs corrupt each other. Harmless serially, a landmine the moment anyone adds
  `-n auto`. Fix by suffixing the DB name with `PYTEST_XDIST_WORKER`/PID.
- **Score is no longer rendered anywhere in the SPA** (the badge was removed
  when scores went from 0–100 ints to small, sometimes-negative floats). Decide
  whether to show it in a form that reads sensibly.
- Finish tagging the remaining ~2,935 jobs (~$1.70) when a fuller corpus is
  wanted.
- Dead `resume_text` threading through `AgentState`; the no-op `ingest` graph
  node; `state.py`'s `Job`/`RankedJob` TypedDicts no longer describing what
  `fetch_candidates` actually emits.
- `ix_jobs_skill_tags` is in the ORM now, but `db/models.py` still has no other
  `__table_args__` — keep an eye on autogenerate.
- `served_jobs.match_record` is written but never read back.

---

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
