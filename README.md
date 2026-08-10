# Lewis

An agent that automates finding job roles for you. You give it your **resume** and a
few sentences about the roles you want (e.g. *"new grad, high-growth FDE roles in San
Francisco"*); it searches a pre-tagged Postgres corpus of Greenhouse/Ashby postings
and surfaces the best few — never repeating a job it has already shown you (scoped to
your *hard* preferences, so loosening a dealbreaker makes previously-shown jobs
eligible again).

Job postings are tagged once at ingest, not fetched live per search. Three narrow,
schema-constrained LLM calls project job postings, the resume, and the conversation
into one shared taxonomy; everything between those projections — hard filters,
scoring, ranking — is deterministic Python and SQL.

- **Design:** [`docs/superpowers/specs/2026-08-06-lewis-architecture-design.md`](docs/superpowers/specs/2026-08-06-lewis-architecture-design.md)
- **Job-matching redesign design:** [`docs/superpowers/specs/2026-08-09-job-matching-redesign-design.md`](docs/superpowers/specs/2026-08-09-job-matching-redesign-design.md)
- **PRDs:** [`docs/prd/`](docs/prd/)
- **Plans:** [`docs/superpowers/plans/`](docs/superpowers/plans/)

## Stack

| Layer | Choice |
|---|---|
| Backend | FastAPI + LangGraph (Python 3.12) |
| DB | Postgres + SQLAlchemy 2.0 (async) + Alembic |
| Matching | Jobs tagged once at ingest into a shared taxonomy (`lewis_api/agent/taxonomy.py`); deterministic hard filters + weighted scoring in SQL/Python, no LLM in the match path |
| Auth | JWT in an httpOnly cookie (argon2id hashing) |
| Frontend | React + Vite + TypeScript + Tailwind |
| Agent LLM | Claude, default `claude-haiku-4-5` (env `AGENT_MODEL`) |
| Local dev | Docker Compose (Postgres) |

This repo is a monorepo: the backend lives in [`apps/api`](apps/api), the frontend
in [`apps/web`](apps/web).

## Prerequisites

- [Docker](https://www.docker.com/) (for local Postgres)
- [`uv`](https://docs.astral.sh/uv/) (Python dependency manager)

## Setup & run (backend)

```bash
# 1. Copy env template and add your Anthropic key
cp .env.example .env          # then set ANTHROPIC_API_KEY (needed by the agent)

# 2. Start Postgres
docker compose up -d db

# 3. Apply migrations
cd apps/api
uv sync
uv run alembic upgrade head

# 4. Seed the job corpus — required. Skip this and every search silently
#    returns zero results: fetch_candidates only returns jobs that are open
#    and tagged, and a fresh install's `jobs` table is empty.
uv run python scripts/seed_jobs.py --dry-run     # free: fetch + upsert only, no tagging — check the fetch path first
uv run python scripts/seed_jobs.py --boards 90   # makes live Anthropic calls and costs real money: ~$1.50 on Haiku for ~5,500 jobs, and takes a while

# 5. Run the API (also serves the built SPA from apps/web/dist in prod)
uv run uvicorn lewis_api.main:app --reload --port 8000
```

The seed is resumable and idempotent: `tag_untagged` only selects rows whose
`taxonomy_version` is stale, so re-running the same command later finishes an
interrupted seed without re-paying for jobs already tagged. A job whose tagging
never completed is simply invisible to search, not broken.

Health check: <http://localhost:8000/api/health>

## Tests

```bash
cd apps/api
uv run pytest -q          # 221 tests; auto-creates + uses the lewis_test database
uv run ruff check .       # lint
uv run black --check .    # format
```

`tests/conftest.py` creates and drops schema against one shared `lewis_test`
database per test. Run pytest **one process at a time** — `-n auto` or any other
parallel runner will corrupt runs.

Frontend: `cd apps/web && pnpm test` (39 tests, Vitest) and `pnpm typecheck` — see
[Frontend (web app)](#frontend-web-app) below.

`scripts/dump_fixtures.py` freezes a company-diverse slice of the real tagged
corpus into `apps/api/tests/fixtures/tagged_jobs.json`; the golden matcher tests
pin their expected orderings against it. Regenerate it only deliberately —
doing so changes what those tests assert.

## API

| Method + path | Purpose |
|---|---|
| `POST /api/auth/signup` · `login` · `logout` · `GET /api/auth/me` | Cookie-based JWT auth |
| `GET /api/profile` · `POST /api/profile/resume` · `PUT /api/profile/prefs` · `PUT /api/profile/name` | Resume (PDF/DOCX) + preferences |
| `GET /api/jobs` · `POST /api/jobs` · `DELETE /api/jobs/{id}` | Saved jobs |
| `POST /api/chat` | **Streaming agent search (SSE)** |

`POST /api/profile/resume` makes an LLM call (`extract_experience`) to project the
resume into the shared taxonomy, so it needs `ANTHROPIC_API_KEY` and costs a little
per upload.

### Quick smoke test

```bash
curl -i -c cookies.txt -X POST localhost:8000/api/auth/signup \
  -H 'content-type: application/json' -d '{"email":"you@example.com","password":"hunter2"}'
curl -s -b cookies.txt localhost:8000/api/auth/me
```

### Chat (agent search)

Requires `ANTHROPIC_API_KEY` set in `.env`. `POST /api/chat` streams Server-Sent
Events: `status`, `narrative` (with streaming `narrative_delta` chunks), `clarify`
(with streaming `clarify_delta` chunks), `result`, `done`.

Each message is classified into one of six intents — state preferences, request
jobs, refine from an example job, ask about a shown job, smalltalk, or
out-of-scope — and routed accordingly, with a graceful reply for anything outside
what Lewis does. Matching itself is deterministic: your stated preferences filter
and score the pre-tagged corpus in SQL/Python (Claude, default Haiku, only for
projecting text into the taxonomy). Your resume contributes to the score but never
filters, so someone with two years' experience asking for senior roles still sees
senior roles. Every result carries a match record, and the narration may only
describe what that record supports — it can't claim a fit the matcher didn't find.
Results never repeat a job already shown, scoped to your *hard* preferences: change
a dealbreaker and previously-shown jobs become eligible again.

```bash
curl -N -s -b cookies.txt -X POST localhost:8000/api/chat \
  -H 'content-type: application/json' \
  -d '{"message":"forward deployed engineer roles, remote OK","conversation_id":"c1"}'
```

Send follow-up messages with the same `conversation_id` to continue a conversation
(e.g. to answer a clarifying question); use a new id to start fresh.

## Frontend (web app)

React + Vite + TypeScript + Tailwind SPA in [`apps/web`](apps/web): signup/login, a
one-time resume-upload onboarding gate, a streaming chat that consumes `/api/chat`,
and a saved-jobs view. Requires `pnpm` (`corepack enable pnpm`).

```bash
cd apps/web
pnpm install
pnpm dev        # http://localhost:5173, proxies /api → http://localhost:8000
pnpm test       # Vitest, 39 tests
pnpm typecheck  # tsc --noEmit
pnpm build      # outputs dist/ (deployed by Vercel in prod)
```

In production the SPA and the API are deployed separately: Vercel serves the
built `apps/web/dist` as static files, and Railway runs the API image built
from [`apps/api/Dockerfile`](apps/api/Dockerfile). Both live under one
registrable domain, so they are cross-origin but same-site and the session
cookie keeps working. Local development is unchanged — the Vite proxy makes
the dev loop same-origin.

## Project status

- ✅ **Plan 1 — Foundation & Backend** (auth, profile, jobs, DB, migrations)
- ✅ **Plan 2 — Agent core & chat** (LangGraph agent + `/api/chat` SSE)
- ✅ **Plan 3 — Frontend** (React SPA: signup, onboarding, streaming chat, saved jobs)
- ✅ **Job-matching redesign** (pre-tagged Postgres corpus + shared taxonomy,
  deterministic SQL/Python matcher, match records, intent-routed chat)

**Lewis is a complete, runnable product:** `docker compose up -d db`, run migrations,
seed the job corpus (`scripts/seed_jobs.py` — see Setup & run above), build the web
app, and start the API — signup → upload resume → chat to find roles → save the
best ones.
