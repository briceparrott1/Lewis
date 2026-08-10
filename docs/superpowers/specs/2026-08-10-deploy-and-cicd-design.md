# Deploy & CI/CD — Design

**Date:** 2026-08-10
**Status:** Approved, ready for planning

Splits Lewis into two independently deployed artifacts — a static SPA on Vercel and
a containerized API on Railway — under one registrable domain, and adds the CI that
currently does not exist.

---

## Problem

1. **There is no CI.** `.github/workflows/` does not exist. The 221 backend tests, 39
   frontend tests, `ruff`, `black`, and `tsc` run only when someone remembers to run
   them locally. Nothing prevents a red commit from reaching `main`.
2. **There is no deploy.** The app has never run anywhere but localhost.
3. **Neither Dockerfile produces a reproducible build, and there are two of them.**
   - The root [`Dockerfile`](../../../Dockerfile) copies `apps/web/pnpm-lock.yaml*`,
     which matches nothing — the lockfile is a workspace lockfile at the repo root with
     `apps/web` as its only importer. `pnpm install --frozen-lockfile` therefore fails
     over to an unpinned `pnpm install`.
   - [`apps/api/Dockerfile`](../../../apps/api/Dockerfile) copies `pyproject.toml` but
     never `uv.lock`, so `uv sync --no-dev` resolves dependencies fresh on every build.
   - Both use a permissive glob or an omission that fails silently. Nothing surfaces
     either, because no CI builds an image.

## Goal

Get Lewis deployed, with tests gating what reaches production, and with the service
boundaries that make later scale work possible: independent deploy cadence, a
horizontally scalable API, and a place to put corpus workers.

The split is chosen deliberately over the simpler single-container deploy. At current
scale a single container is less work; the split is being taken on for the distributed
systems seams it creates, with that tradeoff understood and accepted.

## Non-goals (deferred to follow-on specs)

- Replacing `MemorySaver` with `AsyncPostgresSaver`. Required before the API can run
  more than one instance — see the constraint under Architecture.
- The corpus maintenance worker (find new jobs, retire stale ones)
- Splitting `identity` and `corpus` into separate Postgres schemas
- Moving JWT signing from HS256 to RS256/EdDSA
- Third-party auth. Explicitly rejected for now — see Decisions.
- A staging environment

---

## Architecture

```
                        browser
                       /       \
              html, js/         \ fetch + sse, cookies
                     /           \
      talkwithlewis.com       api.talkwithlewis.com
       (vercel, static)     (railway, fastapi × 1 — see below)
                                /       \
                           sql /         \ llm calls
                              /           \
                       postgres         anthropic api
                 (railway, same region)    (external)
```

Two origins, **one registrable domain**. This is load-bearing: `talkwithlewis.com` and
`api.talkwithlewis.com` share an eTLD+1, so requests between them are cross-origin but
**same-site**. Consequences:

- `SameSite=Lax` cookies keep working. No `SameSite=None`, no third-party cookie
  blocking, no Safari/Chrome divergence.
- No proxy hop in front of `/api/chat`, so SSE streams directly to the browser.
- CORS is required (cross-origin), but as a static allowlist rather than a workaround.

Deploying to `*.vercel.app` + `*.up.railway.app` would be genuinely cross-site — both
are on the Public Suffix List — and would break cookie auth in a browser-dependent way.
**A custom domain is a prerequisite, not a polish step.**

### Constraint: the API must run exactly one instance

[`main.py:24-26`](../../../apps/api/lewis_api/main.py) builds the LangGraph agent with
`MemorySaver()` — an in-process, in-memory checkpointer. Conversation and clarify state
therefore lives in the process, not in Postgres. Two consequences:

- **Replicas must stay at 1.** With more, a user's clarify state sits on whichever
  instance served the first turn; a follow-up routed elsewhere silently loses it. The
  symptom is intermittent context loss that looks like a model failure, not an
  infrastructure one.
- **Every deploy drops in-flight conversation state**, because the process restarts.

Neither blocks this deploy — Railway defaults to one replica and there are no users — but
the API is *not* horizontally scalable until `MemorySaver` is replaced with
`AsyncPostgresSaver`. `langgraph-checkpoint-postgres` is already a dependency in
[`pyproject.toml`](../../../apps/api/pyproject.toml), so the swap is a code change with
tests rather than a new dependency. It is a **follow-on spec**, and it is the real
prerequisite for scaling out.

**The domain is registered: `talkwithlewis.com`.** Being a `.com` it is not
HSTS-preloaded, so the hostname remains usable over plain HTTP if that is ever needed —
one fewer one-way door than a `.dev` or `.app` would have been.

The domain appears in configuration only, never in source: the API learns its allowed
origin from `CORS_ORIGINS` and the SPA learns its API host from `VITE_API_URL`. Nothing
in the codebase should hardcode it.

---

## CI

One workflow, `.github/workflows/ci.yml`, on pull requests to `main` and pushes to
`main`. Three parallel jobs; `concurrency` cancels superseded runs on the same PR.

**Job `api`** — `postgres:16` service container with a health check, credentialed
`lewis` / `lewis_local_dev` / `lewis`. These match the fallback in
[`conftest.py:17`](../../../apps/api/tests/conftest.py) exactly, so the suite needs no
`TEST_DATABASE_URL` override and CI stays honest about matching local dev. The
`_ensure_test_db` fixture creates `lewis_test` itself; `POSTGRES_USER` is a superuser
and has the rights to do so.

Steps: install `uv` → `uv sync` (locked via `uv.lock`) → `ruff check .` →
`black --check .` → `pytest`.

No `.env` exists in CI. `pydantic-settings` tolerates a missing `env_file`, and every
default in [`config.py`](../../../apps/api/lewis_api/config.py) is either correct for CI
or unused by the suite. No Anthropic key is needed — `AnthropicLLM` is always
constructed with a fake client in tests.

**Job `web`** — `corepack enable` → `pnpm install --frozen-lockfile` **from the repo
root** → `pnpm --filter lewis-web typecheck` → `test` → `build`. Install must run at the
root because the lockfile is a workspace lockfile. Running `build` matters: `tsc -b` and
`vite build` catch failures `tsc --noEmit` does not.

`corepack enable` is sufficient — and correct — because the new root `package.json`
carries `"packageManager": "pnpm@11.20.0"`. Corepack resolves the version from the
manifest, so the workflow does not restate it. Pinning the version in the workflow instead
would reintroduce exactly the unpinned/duplicated-resolution problem this spec exists to
eliminate.

**The migration-drift gate, in the `api` job.** After the tests, run
`alembic upgrade head` and then `alembic check` against the same service container.

Without this, CI's green signal is actively misleading about deployability. The suite
builds its schema from the models via `Base.metadata.create_all`
([`conftest.py`](../../../apps/api/tests/conftest.py)), no test references Alembic, and
[`pyproject.toml`](../../../apps/api/pyproject.toml) excludes `alembic/versions` from both
ruff and black — so migrations are never run, linted, or compared to the models. Add a
column, forget the migration, and all three jobs pass: the tests get their schema from the
models, so they cannot notice. Railway's pre-deploy `alembic upgrade head` then succeeds
as a **no-op** against a production database missing the column, and every query touching
it 500s.

`upgrade head` proves the migrations actually run; `alembic check` proves they still
describe the models, exiting non-zero when autogenerate would produce operations. Both are
needed — the first catches a broken migration, the second catches a missing one.

The default `database_url` targets the `lewis` database, which is the service container's
`POSTGRES_DB`, while the suite uses `lewis_test`. Separate databases on the same server, so
no env override is needed and the migration run cannot disturb the tests.

**Job `docker`** — `docker build apps/api` without pushing, matching the build context
Railway uses. This is what makes the two lockfile bugs in Problem 3 impossible to
reintroduce: with `uv.lock` copied explicitly rather than globbed, a missing or stale
lockfile fails the build, and CI runs that build on every PR.

Caching on the `uv` cache and pnpm store, keyed on the respective lockfiles.

---

## CD

**Orchestration: platform-native deploys gated by branch protection.** Actions runs CI
on PRs. `main` is protected: CI required, no direct pushes. Railway and Vercel each
watch `main` and deploy themselves. No deploy credentials are stored in GitHub.

The two deploys land seconds apart in nondeterministic order. This is accepted rather
than worked around, because the only robust response is to make API changes
**additive-only** — never remove or rename a field in the same release that stops using
it. Sequencing deploys would paper over skew right up until a rollback reverses the
order.

**Railway, API service.** Auto-deploy on push to `main`, configured explicitly rather
than by autodetect: **Root Directory `apps/api`**, **Builder `Dockerfile`**, **Dockerfile
Path `Dockerfile`**. The root directory sets the build context, which
`apps/api/Dockerfile` depends on (`COPY pyproject.toml uv.lock ./`, `COPY . .`), and it
scopes rebuilds so frontend-only commits do not redeploy the API.
Health check `/api/health`. Custom domain `api.talkwithlewis.com`. Postgres as a database
service in the **same project and region**, reached over the private network so queries
do not incur egress.

**Migrations run as Railway's pre-deploy command**, `/app/.venv/bin/alembic upgrade head`
(not `uv run alembic …` — see the Dockerfile item on why `uv run` re-syncs dev
dependencies at deploy time) — and not in the container entrypoint. [`alembic/env.py:27`](../../../apps/api/alembic/env.py) reads
its URL from `get_settings().database_url` and
[`env.py:72`](../../../apps/api/alembic/env.py) uses `async_engine_from_config`, so
migrations need the same `postgresql+asyncpg://` URL the app does — **the normalizer fixes
both in one place**, and no separate migration URL is required.

- In the entrypoint, migrations run on every instance boot. With more than one instance
  they race, boot couples to migration time, and a bad migration crash-loops every
  instance at once.
- As a pre-deploy step they run exactly once, and failure aborts the deploy while the
  old version keeps serving. A broken migration becomes a failed deploy, not an outage.

Because pre-deploy migrations run **while the old code still serves traffic**, every
migration must be backward compatible with the currently-deployed code. Expand/contract:
add a nullable column → deploy code that writes it → backfill → tighten the constraint in
a later migration.

**Vercel, SPA.** Root Directory `apps/web`, with build command `pnpm build` and output
directory `dist` — both Vercel defaults for a Vite project, so there is nothing to
override. A `vercel.json` supplies the SPA fallback rewrite, taking over the job
[`main.py:51-53`](../../../apps/api/lewis_api/main.py) does today.

This works **because a root `package.json` is added** (see Code changes). Vercel detects
the pnpm workspace from `pnpm-workspace.yaml` plus the root manifest and installs from the
workspace root while building from `apps/web`. Without the root manifest, an
`apps/web`-rooted install finds no lockfile and `--frozen-lockfile` breaks — which is why
an earlier draft of this spec forced the root directory to the repo root instead. Adding
the missing manifest is the upstream fix; forcing the root directory was the workaround.

Verify during implementation: if Vercel's workspace detection does not install from the
root, fall back to Root Directory = repo root with build command
`pnpm --filter lewis-web build` and output `apps/web/dist`. The fallback is a settings
change, not a code change.

**DNS.** Apex `talkwithlewis.com` → Vercel; `www` → redirect to apex; `api.talkwithlewis.com` → CNAME to
the Railway service hostname. Both platforms provision Let's Encrypt certificates once
records resolve.

**Preview deploys are knowingly limited.** Vercel previews get `*.vercel.app`
hostnames, which are cross-*site* from `talkwithlewis.com`: they will not receive the auth
cookie, and CORS will reject them against the production API. Previews verify build and
layout only — **authenticated flows will not work in a preview**. The upgrade path is
Vercel custom preview domains (wildcard subdomains under `talkwithlewis.com`), which makes
previews same-site.

---

## Config and secrets

New settings in [`config.py`](../../../apps/api/lewis_api/config.py):

No `cookie_domain` setting is added. The session cookie stays **host-only**, scoped to
`api.<domain>` by the absence of a `Domain` attribute — see Decisions.
- `cors_origins: list[str] = []` — parsed from a **comma-separated** env value via a
  validator. `pydantic-settings` parses `list[str]` from the environment as JSON by
  default, which fails confusingly on `CORS_ORIGINS=https://talkwithlewis.com`. The empty default
  is correct for local development: the Vite proxy keeps the dev loop same-origin, so no
  CORS is involved and no local configuration is needed.
- a `database_url` validator normalizing a bare `postgresql://` scheme to
  `postgresql+asyncpg://`.

| Where | Variables |
|---|---|
| Railway (API) | `DATABASE_URL` (referenced from the Postgres service, internal), `JWT_SECRET` (freshly generated), `ANTHROPIC_API_KEY`, `COOKIE_SECURE=true`, `CORS_ORIGINS=https://talkwithlewis.com`, `MAX_RESULTS`, `PORT=8000`, `AGENT_MODEL`, optional `LANGFUSE_*` |
| Vercel (SPA) | `VITE_API_URL=https://api.talkwithlewis.com`, production scope only |
| GitHub | none |

`JWT_SECRET` in production must be newly generated, not the local development value.

---

## Code changes

**Backend**

1. [`config.py`](../../../apps/api/lewis_api/config.py) — add `cors_origins` and the
   `database_url` normalizer. Also reconcile `max_results`: the code default is `7` while
   [`.env.example`](../../../.env.example) says `6`, so local and production silently
   disagree. Pick one and make both sources match.
2. [`main.py`](../../../apps/api/lewis_api/main.py) — add `CORSMiddleware` with
   `allow_credentials=True` and explicit origins (no wildcard, which is incompatible with
   credentials). Delete the `_DIST` mount and SPA catch-all at lines 45–53.
3. [`auth/routes.py:22`](../../../apps/api/lewis_api/auth/routes.py) — **no change.**
   `_set_cookie` deliberately sets no `domain`; see Decisions.
3b. [`.env.example`](../../../.env.example) — add `CORS_ORIGINS`, drop
   `TEST_DATABASE_URL` (it belongs in test config, not an app env template). Railway and
   similar platforms prefill their variable editors from this file, so it doubles as the
   deployment checklist and should not advertise variables production must not have.
4. **Consolidate to one Dockerfile.** Delete the root
   [`Dockerfile`](../../../Dockerfile) and keep
   [`apps/api/Dockerfile`](../../../apps/api/Dockerfile) as the single image definition,
   repaired as below. Once Vercel builds the SPA, the root file's `web` stage builds an
   artifact nobody uses, and what remains duplicates the `apps/api` one with a different
   build context. Two Dockerfiles that build the same thing is exactly the parallel path
   CLAUDE.md says to remove upstream rather than maintain.

   The surviving file needs three fixes:

   - **Copy `uv.lock` explicitly**, not via a glob. The glob is what let the root file's
     missing pnpm lockfile pass silently; an explicit `COPY pyproject.toml uv.lock ./`
     fails loudly if the lockfile is ever absent.
   - **Split the dependency layer from the project layer** — `uv sync --no-dev
     --no-install-project` before `COPY . .`, then `uv sync --no-dev` after. Installing
     dependencies before the source exists is both the correct layer-caching order and
     what makes `uv sync` viable with only `pyproject.toml` and `uv.lock` present.
   - **Handle `$PORT`** (see below).
   - **Stop invoking the app through `uv run`.** Confirmed against a real Railway deploy:
     the image builds with `uv sync --no-dev`, but `uv run` re-syncs the environment on
     every invocation using the *default* groups — which include `dev`. The deploy log
     shows `Downloading ruff (10.9MiB)` and `Downloading black (1.8MiB)` during **Starting
     Container**, followed by `Uninstalled 10 packages / Installed 21 packages`. So the
     build-time `--no-dev` is silently undone at runtime: the container reinstalls its
     dependencies on every start, pulls test and lint tooling into production, and makes
     both boot and deploy depend on PyPI being reachable. Call the built virtualenv
     directly — `/app/.venv/bin/uvicorn` in `CMD`, and `/app/.venv/bin/alembic upgrade
     head` as Railway's pre-deploy command — so the image runs exactly what it built, with
     no network access required to start.

**The `$PORT` change is required, not cosmetic.** The current `CMD` is exec-form with
`--port 8000` hardcoded, and exec form performs no shell expansion, so `${PORT}` would be
passed as a literal string. Use `--port ${PORT:-8000}` under a shell or an entrypoint that
reads the environment; the `:-8000` default keeps `docker compose` and local runs working
unchanged.

**Pin the port on both sides: `PORT=8000` as a Railway variable, and target port `8000`
on the custom domain.** Railway decides the routing target separately from whatever the
container listens on, so leaving the port to auto-detection creates an invisible coupling
between two independently-configured values. When they disagree the health check hits a
dead port, which is indistinguishable in the logs from the application having crashed.
Pinning both to 8000 also makes `docker run` locally and production listen on the same
port via the `:-8000` fallback.

**Workspace**

4b. **Add a root `package.json`** — `{ "name": "lewis", "private": true,
   "packageManager": "pnpm@11.20.0" }`. A pnpm workspace is expected to have a root
   manifest; this repo has `pnpm-workspace.yaml` and a root lockfile but no root
   `package.json`, and that omission is the shared root cause behind three separate
   symptoms: Vercel and Railway both mis-autodetecting `apps/web`, and CI having no
   declarative pnpm version to resolve. Adding it fixes all three upstream instead of
   working around each.

**Frontend**

5. [`api.ts:1`](../../../apps/web/src/api.ts) — `BASE` becomes
   `import.meta.env.VITE_API_URL ?? "/api"`.
6. [`sse.ts:26`](../../../apps/web/src/lib/sse.ts) — use that shared base instead of its
   hardcoded `/api/chat`.
7. New `vercel.json` with the SPA rewrite.

With `VITE_API_URL` unset, `BASE` falls back to `/api` and the existing Vite proxy
handles it, so **local development is unchanged** and the split does not leak into the
dev loop.

**Tests**

- CORS preflight accepted from an allowed origin, rejected otherwise.
- The session cookie is set with **no** `Domain` attribute, so it stays host-only.
- `database_url` normalization, both the bare and already-prefixed forms.
- Frontend base-URL resolution with and without `VITE_API_URL`.
- Delete [`test_spa.py`](../../../apps/api/tests/test_spa.py). Once the static mount is
  gone, its assertion only duplicates `test_health.py`. Per CLAUDE.md, remove upstream
  rather than preserve an exception.

---

## Decisions worth not re-litigating

1. **One domain, two subdomains — not two platform hostnames.** The same-site property
   is the entire reason cookie auth survives the split. Without it, auth breaks
   differently in every browser.
1b. **The session cookie stays host-only — no `Domain` attribute, and no
   `cookie_domain` setting.** Cookies are sent based on the destination host, not the
   page that initiated the request, so a host-only cookie on `api.talkwithlewis.com` is
   already delivered by `fetch` calls originating from `talkwithlewis.com` (`SameSite=Lax`
   permits it, because the two are same-site). Adding `Domain=.talkwithlewis.com` would
   only *widen* the scope, attaching the session token to every static asset request to
   the Vercel origin, which neither needs nor should see it. Narrower is strictly better,
   and the unused knob is not worth adding.
2. **Third-party auth rejected for now.** The existing ~70 lines (argon2 + httpOnly JWT
   cookie) are a correct implementation of the hard parts. A provider would add a network
   dependency to the auth path, make migration one-way (you stop holding password hashes),
   and delete an instructive subsystem. Revisit for SSO/SAML or MFA. The valuable piece of
   the "auth as a service boundary" lesson is issuance/verification asymmetry, which is a
   signing-scheme change (HS256 → RS256), not a vendor.
3. **One Postgres instance.** The schema is more separable than expected —
   [`saved_jobs`](../../../apps/api/lewis_api/db/models.py) denormalizes `company`,
   `title`, `url` rather than FK-ing into `jobs`, and `served_jobs` references the corpus
   by a plain string `job_key` — but candidate fetch must join `served_jobs` (user data)
   against `jobs` (corpus), and across two databases that becomes an application-level
   join that loses the index. Logical separation via two schemas is the cheap,
   reversible version; separate instances wait for the corpus to want its own read
   replicas.
4. **The `saved_jobs` denormalization is load-bearing and must be preserved.** It means
   retiring a stale job can never destroy a user's saved list.
5. **Migrations pre-deploy, never in the entrypoint.** See CD.
6. **Additive-only changes for both API contract and schema.** This is what makes
   rollback safe; see Rollback.
7. **The root Dockerfile is deleted rather than fixed, and `apps/api/Dockerfile`
   survives.** Fixing the root file's lockfile copy would produce a correct build of an
   artifact nobody uses. Deleting it removes the web stage, the `_DIST` mount, the Node
   build dependency, and the pnpm bug in one move. `apps/api/Dockerfile` wins because its
   build context is naturally scoped to what it builds, which also lets Railway scope
   rebuilds — frontend-only commits stop redeploying the API.
8. **Both platforms mis-autodetect the monorepo, and the cause is one missing file.**
   Vercel guesses `apps/web` and Railway named its service `lewis-web`, both having found
   [`apps/web/package.json`](../../../apps/web/package.json) as the only manifest in the
   repo. The fix is to add the root `package.json` a pnpm workspace should already have,
   not to override the root directory on each platform. With it, Vercel's guess of
   `apps/web` becomes *correct* and Railway still needs `apps/api` set explicitly (the API
   is genuinely not where the Node manifest is).

---

## Verification

In order, after the first deploy:

1. CI green on the PR.
2. `curl https://api.talkwithlewis.com/api/health` returns `{"status": "ok"}`.
3. Load `https://talkwithlewis.com`, sign up.
4. `Set-Cookie` carries `Secure; HttpOnly; SameSite=Lax` and **no** `Domain` attribute.
5. The cookie rides a subsequent XHR to `api.talkwithlewis.com` (i.e. `/api/auth/me` succeeds).
6. `/api/chat` streams **incrementally**, not as one lump at the end.
7. A disallowed origin fails CORS preflight.

Step 6 is the one not to skip. Buffered SSE passes every test and only manifests in a
browser.

**First-deploy ordering.** `CORS_ORIGINS` needs the Vercel domain and `VITE_API_URL`
needs the Railway domain — a circular dependency. Provision both services, attach both
custom domains, then set variables, then redeploy both. Otherwise the first deploy lands
in a broken intermediate state that looks like a real bug.

## Rollback

Railway and Vercel both retain prior deployments and redeploy them in seconds.
**Migrations do not roll back that way.** That asymmetry is why expand/contract is
load-bearing rather than ceremony: if every migration is additive, rolling code back is
always safe because the new columns are merely unused. Violate it once and instant
rollback stops being instant.

## To verify against platform docs during implementation

These change often enough that they should be confirmed rather than taken from this
document:

- Availability of Railway's pre-deploy command on the chosen plan.
- Railway's exact internal-vs-public database variable names.
- Railway's private network is IPv6-only; `postgres.railway.internal` resolves AAAA.
  This is the usual cause of "works publicly, times out privately."
- Current Railway and Vercel pricing. Set a spend limit on the Railway project —
  billing is usage-based (vCPU, memory, egress), not a flat instance fee.
