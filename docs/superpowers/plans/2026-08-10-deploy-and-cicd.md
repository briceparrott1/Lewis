# Deploy & CI/CD Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add the CI that currently does not exist, then split Lewis into two independently deployed artifacts — a static SPA on Vercel at `talkwithlewis.com` and a containerized API on Railway at `api.talkwithlewis.com`.

**Architecture:** One GitHub Actions workflow with three parallel jobs (`api`, `web`, `docker`) gates every PR to `main`. Deploys are platform-native: Railway and Vercel each watch `main` and deploy themselves, with branch protection as the only gate. Both hostnames sit under one registrable domain, so the cross-origin split stays *same-site* and the existing `SameSite=Lax` cookie auth survives untouched.

**Tech Stack:** GitHub Actions, Docker, Railway, Vercel, FastAPI + Starlette `CORSMiddleware`, pydantic-settings, uv, pnpm workspaces, Vite.

**Spec:** [docs/superpowers/specs/2026-08-10-deploy-and-cicd-design.md](../specs/2026-08-10-deploy-and-cicd-design.md)

## Global Constraints

- **Backend commands run from `apps/api/`.** Tests: `uv run pytest <path> -v`.
  Lint/format: `uv run ruff check .` and `uv run black --check .`. Both must
  pass before every commit.
- **Frontend commands run from the repo root**, always via `--filter`:
  `pnpm install --frozen-lockfile`, `pnpm --filter lewis-web typecheck`,
  `pnpm --filter lewis-web test`, `pnpm --filter lewis-web build`.
  `pnpm-lock.yaml` is a **workspace** lockfile at the repo root with `apps/web`
  as its only importer, and there is no root `package.json`. Installing from
  inside `apps/web` is wrong and breaks `--frozen-lockfile`.
- **Baseline to preserve:** 221 backend tests, 39 frontend tests, `ruff` and
  `black` clean, `tsc --noEmit` clean. No task may reduce these numbers except
  where it explicitly deletes a named test.
- **The domain never appears in source.** The API learns its allowed origin
  from `CORS_ORIGINS`; the SPA learns its API host from `VITE_API_URL`. If you
  are about to type `talkwithlewis.com` into a `.py` or `.ts` file, stop.
- **No `cookie_domain` setting.** The session cookie stays host-only — no
  `Domain` attribute. This was a deliberate reversal during design; do not
  reintroduce it. `auth/routes.py` gets **no source change**.
- **DB tests need a running local Postgres** (`docker compose up -d db` from the
  repo root). `tests/conftest.py` creates and drops the schema per test and
  defaults `TEST_DATABASE_URL` to
  `postgresql+asyncpg://lewis:lewis_local_dev@localhost:5432/lewis_test`.
- **No live Anthropic calls in tests.** `AnthropicLLM` is always constructed
  with a fake client. No task in this plan spends API budget.
- `Settings` uses `extra="ignore"`, so a misspelled env var is silently
  discarded rather than raising. Double-check every variable name you type.
- Commit after every task. Conventional-commit prefixes (`feat:`, `fix:`,
  `chore:`, `ci:`, `test:`, `docs:`).

## Phase overview and blocking

| Phase | Tasks | Nature | Blocked on |
|---|---|---|---|
| 1 — CI | 1–4 | Pure code, except the branch-protection step in Task 4 | Nothing. **Independently mergeable.** |
| 2 — Backend code | 5–7 | Pure code | Phase 1 merged (so CI gates it) |
| 3 — Frontend code | 8 | Pure code | Nothing (parallel with Phase 2) |
| 4 — Platform & verification | 9–13 | Mostly **manual dashboard/DNS work** | Domain DNS access, Railway account, Vercel account |

Phase 1 is the highest-value half and has no dependency on the domain, DNS, or
any hosting platform. **Merge it on its own** before starting Phase 2. Right
now 221 backend tests and 39 frontend tests gate nothing.

Tasks that require the user to click in a third-party UI are marked
**[MANUAL]** in their heading. A subagent cannot complete those; it must stop
and hand the checklist back.

## File Structure

**Created:**
- `.github/workflows/ci.yml` — the only CI workflow
- `apps/api/.dockerignore` — keeps the host `.venv` out of the build context
- `apps/api/tests/test_config.py` — settings validators
- `apps/api/tests/test_cors.py` — CORS preflight behavior
- `apps/web/src/vite-env.d.ts` — types `import.meta.env.VITE_API_URL`
- `vercel.json` — SPA fallback rewrite

**Modified:**
- `apps/api/lewis_api/config.py` — `cors_origins`, `database_url` normalizer,
  container-safe `env_file`, `max_results` reconciliation
- `apps/api/lewis_api/main.py` — `create_app()` factory + `CORSMiddleware`;
  static mount and SPA catch-all removed
- `apps/api/Dockerfile` — explicit lock copy, split dependency layer, `$PORT`
- `apps/api/tests/test_auth.py` — host-only cookie assertion
- `apps/web/src/api.ts` — exported `BASE` derived from `VITE_API_URL`
- `apps/web/src/lib/sse.ts` — uses the shared `BASE`
- `apps/web/src/api.test.ts`, `apps/web/src/lib/sse.test.ts`
- `.env.example` — `CORS_ORIGINS` added, `TEST_DATABASE_URL` dropped,
  `MAX_RESULTS` reconciled
- `README.md`, `status.md`

**Deleted:** root `Dockerfile`, `apps/api/tests/test_spa.py`.

---

# Phase 1 — CI

Nothing here depends on the domain or on any hosting platform. This phase is
meant to be merged on its own.

## Task 1: CI workflow with the `api` job

**Files:**
- Create: `.github/workflows/ci.yml`

**Interfaces:**
- Consumes: nothing.
- Produces: a workflow named `CI` with a job id `api`. Tasks 2 and 3 add jobs
  `web` and `docker` to the same file; Task 4 requires all three as status
  checks.

The `postgres:16` service credentials (`lewis` / `lewis_local_dev` / `lewis`)
are chosen to match `tests/conftest.py`'s fallback **exactly**, so the suite
needs no `TEST_DATABASE_URL` override and CI stays honest about matching local
dev. `POSTGRES_USER` is a superuser, so the `_ensure_test_db` fixture can
`CREATE DATABASE lewis_test` itself.

No `.env` exists in CI (it is gitignored). `pydantic-settings` tolerates a
missing `env_file`, and every default in `config.py` is either correct for CI or
unused by the suite. **No Anthropic key is needed.**

- [ ] **Step 1: Write the workflow**

```yaml
# .github/workflows/ci.yml
name: CI

on:
  pull_request:
    branches: [main]
  push:
    branches: [main]

# A newer push to the same PR makes the in-flight run obsolete. Runs on `main`
# are the historical record, so those are never cancelled.
concurrency:
  group: ${{ github.workflow }}-${{ github.ref }}
  cancel-in-progress: ${{ github.event_name == 'pull_request' }}

jobs:
  api:
    runs-on: ubuntu-latest
    defaults:
      run:
        working-directory: apps/api
    services:
      # Credentials match tests/conftest.py's TEST_DATABASE_URL fallback, so
      # the suite needs no env override. POSTGRES_USER is a superuser, which
      # is what lets the _ensure_test_db fixture CREATE DATABASE lewis_test.
      postgres:
        image: postgres:16
        env:
          POSTGRES_USER: lewis
          POSTGRES_PASSWORD: lewis_local_dev
          POSTGRES_DB: lewis
        ports:
          - 5432:5432
        options: >-
          --health-cmd "pg_isready -U lewis"
          --health-interval 5s
          --health-timeout 5s
          --health-retries 10
    steps:
      - uses: actions/checkout@v4

      - name: Install uv
        uses: astral-sh/setup-uv@v5
        with:
          python-version: "3.12"
          enable-cache: true
          cache-dependency-glob: apps/api/uv.lock

      # --locked fails if uv.lock is stale rather than silently updating it.
      - run: uv sync --locked
      - run: uv run ruff check .
      - run: uv run black --check .
      - run: uv run pytest -q
```

- [ ] **Step 2: Verify the YAML parses**

Run from the repo root:

```bash
python3 -c "import yaml,sys; yaml.safe_load(open('.github/workflows/ci.yml')); print('yaml ok')"
```

Expected: `yaml ok`

- [ ] **Step 3: Run the job's exact commands locally**

This is the local equivalent of what the job does. It proves the commands are
right before spending a CI round trip.

```bash
docker compose up -d db
cd apps/api
uv sync --locked
uv run ruff check .
uv run black --check .
uv run pytest -q
```

Expected: `uv sync --locked` succeeds (no "lockfile is out of date"), ruff and
black report no issues, and pytest reports `221 passed`.

- [ ] **Step 4: Commit**

```bash
git add .github/workflows/ci.yml
git commit -m "ci: add CI workflow with the api job (postgres service, ruff, black, pytest)"
```

---

## Task 2: `web` job

**Files:**
- Modify: `.github/workflows/ci.yml`

**Interfaces:**
- Consumes: the `CI` workflow from Task 1.
- Produces: a job id `web`.

`pnpm/action-setup` is used with an explicit `version` rather than bare
`corepack enable`, because there is no root `package.json` and therefore no
`packageManager` field for corepack to read — it would fall back to whatever
version it happens to bundle, which is exactly the kind of unpinned resolution
this spec exists to eliminate. `11.20.0` is the version in local use;
`pnpm-lock.yaml` is `lockfileVersion: '9.0'`.

`actions/setup-node` must come **after** `pnpm/action-setup` so that
`cache: pnpm` can find the pnpm binary. It caches the pnpm store keyed on
`pnpm-lock.yaml`.

Running `build` matters and is not redundant with `typecheck`: `build` is
`tsc -b && vite build`, which catches project-reference and bundler failures
that `tsc --noEmit` does not.

- [ ] **Step 1: Append the job**

Add to the end of `.github/workflows/ci.yml`, at the same indentation as `api:`:

```yaml
  web:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4

      # No root package.json means no `packageManager` field, so corepack has
      # nothing to pin against — the version is stated here instead.
      - uses: pnpm/action-setup@v4
        with:
          version: 11.20.0

      # Must follow pnpm/action-setup: `cache: pnpm` needs the pnpm binary.
      - uses: actions/setup-node@v4
        with:
          node-version: 22
          cache: pnpm

      # From the repo root, not apps/web: pnpm-lock.yaml is a workspace
      # lockfile whose only importer is apps/web.
      - run: pnpm install --frozen-lockfile
      - run: pnpm --filter lewis-web typecheck
      - run: pnpm --filter lewis-web test
      # tsc -b && vite build catches failures tsc --noEmit does not.
      - run: pnpm --filter lewis-web build
```

- [ ] **Step 2: Verify the YAML parses and both jobs are present**

```bash
python3 -c "import yaml; d=yaml.safe_load(open('.github/workflows/ci.yml')); print(sorted(d['jobs']))"
```

Expected: `['api', 'web']`

- [ ] **Step 3: Run the job's exact commands locally**

From the repo root:

```bash
pnpm install --frozen-lockfile
pnpm --filter lewis-web typecheck
pnpm --filter lewis-web test
pnpm --filter lewis-web build
```

Expected: install reports `Lockfile is up to date`, typecheck is silent,
`Tests  39 passed (39)`, and the build writes `apps/web/dist`.

- [ ] **Step 4: Commit**

```bash
git add .github/workflows/ci.yml
git commit -m "ci: add web job (pnpm from repo root, typecheck, test, build)"
```

---

## Task 3: `docker` job

**Files:**
- Modify: `.github/workflows/ci.yml`

**Interfaces:**
- Consumes: the `CI` workflow from Tasks 1–2.
- Produces: a job id `docker`.

The build context is `apps/api`, matching the **Root Directory** Railway will
be configured with in Task 9. This job is what makes the lockfile bugs in the
spec's Problem 3 impossible to reintroduce: once Task 7 copies `uv.lock` by
name instead of by glob, a missing or stale lockfile fails this build, and this
build runs on every PR.

The job passes against today's `apps/api/Dockerfile` (verified), so it can land
now; Task 7 changes what it is actually proving.

- [ ] **Step 1: Append the job**

Add to the end of `.github/workflows/ci.yml`:

```yaml
  docker:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      # Context is apps/api, matching the Root Directory Railway builds from.
      # Built, never pushed — this is a compile check for the image.
      - run: docker build -t lewis-api:ci apps/api
```

- [ ] **Step 2: Verify the YAML parses and all three jobs are present**

```bash
python3 -c "import yaml; d=yaml.safe_load(open('.github/workflows/ci.yml')); print(sorted(d['jobs']))"
```

Expected: `['api', 'docker', 'web']`

- [ ] **Step 3: Run the job's exact command locally**

```bash
docker build -t lewis-api:ci apps/api
```

Expected: the build completes. It takes a few minutes today, because the
current Dockerfile resolves dependencies fresh — Task 7 fixes that.

- [ ] **Step 4: Commit**

```bash
git add .github/workflows/ci.yml
git commit -m "ci: add docker job building apps/api with Railway's build context"
```

---

## Task 4: Land CI and make it gate `main` [MANUAL — GitHub settings]

**Files:** none (repository settings only).

**Interfaces:**
- Consumes: jobs `api`, `web`, `docker` from Tasks 1–3.
- Produces: a protected `main` that requires all three checks. Every later task
  in this plan assumes CI runs on its PR.

This is where Phase 1 becomes independently mergeable. Steps 3 and 4 happen in
the GitHub web UI and cannot be done by an agent.

- [ ] **Step 1: Push the branch and open a PR**

```bash
git push -u origin deploy-and-cicd
gh pr create --base main --title "ci: gate main on backend, frontend, and image builds" \
  --body "Adds .github/workflows/ci.yml with three parallel jobs: api (postgres:16 service, ruff, black, 221 pytest), web (pnpm from repo root, typecheck, 39 vitest, build), and docker (builds apps/api). No deploy changes."
```

- [ ] **Step 2: Watch all three jobs go green**

```bash
gh pr checks --watch
```

Expected: `api`, `web`, and `docker` all pass. If `api` fails on the database,
confirm the service credentials in the workflow match `conftest.py`'s fallback
exactly — a mismatch there is the likeliest cause.

- [ ] **Step 3: [MANUAL] Require the checks on `main`**

In the GitHub web UI: **Settings → Rules → Rulesets → New branch ruleset**
(or **Settings → Branches → Add branch protection rule**).

- Target branch: `main`
- Enable **Require status checks to pass** and select `api`, `web`, `docker`
  (they only appear in the picker after Step 2 has run them at least once)
- Enable **Require a pull request before merging**
- Enable **Block force pushes**

- [ ] **Step 4: [MANUAL] Verify the gate is real**

Confirm the PR now shows all three checks as *Required*, and that the
"Merge" button is blocked while any check is pending.

- [ ] **Step 5: Merge**

Phase 1 ships on its own. Merge this PR before starting Phase 2, so the
remaining phases are themselves gated.

---

# Phase 2 — Backend code changes

All pure code. No dependency on the domain or on either platform.

## Task 5: Settings — CORS origins, async driver, and reconciled `MAX_RESULTS`

**Files:**
- Modify: `apps/api/lewis_api/config.py`
- Modify: `.env.example`
- Test: `apps/api/tests/test_config.py` (create)

**Interfaces:**
- Consumes: nothing.
- Produces: `Settings.cors_origins: list[str]` (empty by default) and a
  `database_url` that always carries the `+asyncpg` driver. Task 6 reads
  `get_settings().cors_origins`.

Three things travel together here because they are all one file's contract with
its deployment environment:

1. **`cors_origins`.** `pydantic-settings` decodes `list[str]` from the
   environment as **JSON** *before* any validator runs, so
   `CORS_ORIGINS=https://talkwithlewis.com` raises a `SettingsError` rather
   than reaching a `mode="before"` validator. The `NoDecode` annotation
   (pydantic-settings ≥ 2.6; the lock has 2.14.2) turns that decoding off, and
   *then* the validator sees the raw string. This is verified — without
   `NoDecode` the plain `list[str]` form fails.
2. **The `database_url` normalizer.** Railway hands out a bare
   `postgresql://`; the async stack needs `postgresql+asyncpg://`.
   `db/base.py` builds its engine from this value at import time, so
   normalizing in the setting fixes every consumer at once.
3. **`_ROOT_ENV`.** Today's `parents[3]` **crashes the container on import**:
   in the image the source lives at `/app/lewis_api/config.py`, which has only
   three ancestors, so `parents[3]` raises `IndexError` and uvicorn never
   starts. This is verified by running the image. It is not in the spec, but
   the API cannot deploy without it.

Plus the reconciliation the spec calls for: `config.py` says `max_results = 7`
while `.env.example` says `6`. Pick **7** (the code default, and what the
running system actually uses) and make `.env.example` agree — then add a test
so they cannot drift apart again.

- [ ] **Step 1: Write the failing test**

```python
# apps/api/tests/test_config.py
from pathlib import Path

from lewis_api.config import Settings, get_settings

_ENV_EXAMPLE = Path(__file__).resolve().parents[3] / ".env.example"


def test_bare_postgres_scheme_gains_the_asyncpg_driver():
    settings = Settings(database_url="postgresql://u:p@host:5432/lewis")
    assert settings.database_url == "postgresql+asyncpg://u:p@host:5432/lewis"


def test_an_already_prefixed_url_is_left_alone():
    url = "postgresql+asyncpg://u:p@host:5432/lewis"
    assert Settings(database_url=url).database_url == url


def test_cors_origins_default_to_empty_for_local_development():
    # Read the class default, not an instance: an instance would pick up the
    # developer's own .env and make this test machine-dependent.
    assert Settings.model_fields["cors_origins"].default == []


def test_cors_origins_parse_from_a_comma_separated_env_value(monkeypatch):
    monkeypatch.setenv("CORS_ORIGINS", "https://a.example.com, https://b.example.com")
    get_settings.cache_clear()
    try:
        assert get_settings().cors_origins == [
            "https://a.example.com",
            "https://b.example.com",
        ]
    finally:
        get_settings.cache_clear()


def test_env_example_agrees_with_the_code_default_for_max_results():
    """`.env.example` doubles as the deployment checklist — Railway and Vercel
    prefill their variable editors from it — so a silent disagreement here
    means local and production behave differently."""
    line = next(
        line
        for line in _ENV_EXAMPLE.read_text().splitlines()
        if line.startswith("MAX_RESULTS=")
    )
    assert int(line.split("=", 1)[1]) == Settings.model_fields["max_results"].default


def test_env_example_does_not_advertise_test_only_variables():
    """TEST_DATABASE_URL belongs to the test harness, not to an app env
    template that a deploy platform will import verbatim."""
    assert "TEST_DATABASE_URL" not in _ENV_EXAMPLE.read_text()
```

- [ ] **Step 2: Run the test to verify it fails**

```bash
cd apps/api
uv run pytest tests/test_config.py -v
```

Expected: FAIL — `test_bare_postgres_scheme_gains_the_asyncpg_driver` asserts
the untouched URL, `test_cors_origins_*` fail with
`KeyError: 'cors_origins'`, and the two `.env.example` tests fail on `6` vs `7`
and on the present `TEST_DATABASE_URL`.

- [ ] **Step 3: Rewrite `config.py`**

```python
# apps/api/lewis_api/config.py
from functools import lru_cache
from pathlib import Path
from typing import Annotated

from pydantic import field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

# The repo-root `.env`, for local development. In the container the source
# lives at `/app`, which has no fourth ancestor — so resolve defensively rather
# than crashing on import. pydantic-settings accepts `env_file=None`, and
# deployments supply real environment variables anyway.
_PARENTS = Path(__file__).resolve().parents
_ROOT_ENV = _PARENTS[3] / ".env" if len(_PARENTS) > 3 else None


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=_ROOT_ENV, extra="ignore")

    database_url: str = (
        "postgresql+asyncpg://lewis:lewis_local_dev@localhost:5432/lewis"
    )
    jwt_secret: str = "change-me-in-prod"
    jwt_expire_days: int = 7
    max_results: int = 7
    cookie_secure: bool = False
    # Empty is correct locally: the Vite proxy keeps the dev loop same-origin,
    # so no CORS is involved and nothing needs configuring.
    cors_origins: Annotated[list[str], NoDecode] = []
    anthropic_api_key: str = ""
    agent_model: str = "claude-haiku-4-5-20251001"
    langfuse_public_key: str = ""
    langfuse_secret_key: str = ""
    langfuse_host: str = "https://cloud.langfuse.com"

    @field_validator("database_url")
    @classmethod
    def _require_async_driver(cls, value: str) -> str:
        """Railway hands out a bare `postgresql://`; the async stack needs asyncpg."""
        if value.startswith("postgresql://"):
            return value.replace("postgresql://", "postgresql+asyncpg://", 1)
        return value

    @field_validator("cors_origins", mode="before")
    @classmethod
    def _split_origins(cls, value: object) -> object:
        """Accept `CORS_ORIGINS=https://a.com,https://b.com`.

        `NoDecode` on the field is what makes this reachable — otherwise
        pydantic-settings tries to JSON-parse the env value first and raises.
        """
        if isinstance(value, str):
            return [origin.strip() for origin in value.split(",") if origin.strip()]
        return value


@lru_cache
def get_settings() -> Settings:
    return Settings()
```

- [ ] **Step 4: Update `.env.example`**

Replace the whole file with:

```dotenv
ANTHROPIC_API_KEY=
JWT_SECRET=change-me-in-prod
POSTGRES_USER=lewis
POSTGRES_PASSWORD=lewis_local_dev
POSTGRES_DB=lewis
DATABASE_URL=postgresql+asyncpg://lewis:lewis_local_dev@db:5432/lewis
JWT_EXPIRE_DAYS=7
MAX_RESULTS=7
COOKIE_SECURE=false
# Comma-separated SPA origins allowed to make credentialed requests.
# Empty locally: the Vite proxy keeps the dev loop same-origin.
CORS_ORIGINS=
AGENT_MODEL=claude-haiku-4-5-20251001
LANGFUSE_PUBLIC_KEY=
LANGFUSE_SECRET_KEY=
LANGFUSE_HOST=https://cloud.langfuse.com
```

`TEST_DATABASE_URL` is gone: `tests/conftest.py` already defaults to the same
value, and this file doubles as the deployment checklist — it must not
advertise variables production should never have.

- [ ] **Step 5: Run the test to verify it passes**

```bash
cd apps/api
uv run pytest tests/test_config.py -v
```

Expected: PASS (6 tests)

- [ ] **Step 6: Run the full backend suite**

```bash
uv run pytest -q
```

Expected: `227 passed` (221 baseline + 6 new).

- [ ] **Step 7: Format, lint, commit**

```bash
cd apps/api
uv run black lewis_api/config.py tests/test_config.py
uv run ruff check .
cd ..
git add apps/api/lewis_api/config.py apps/api/tests/test_config.py .env.example
git commit -m "feat: CORS origins setting, asyncpg URL normalizer, container-safe env_file"
```

Note for the developer running this: your own gitignored `.env` still says
`MAX_RESULTS=6`. Update it to `7` so local behavior matches the template.

---

## Task 6: Cross-origin API — CORS middleware, host-only cookie, no static mount

**Files:**
- Modify: `apps/api/lewis_api/main.py`
- Modify: `apps/api/tests/test_auth.py`
- Test: `apps/api/tests/test_cors.py` (create)
- Delete: `apps/api/tests/test_spa.py`

**Interfaces:**
- Consumes: `get_settings().cors_origins` (Task 5).
- Produces: `lewis_api.main.create_app() -> FastAPI` and the module-level
  `app = create_app()`. `lifespan` keeps its current name and signature —
  `tests/test_main.py` imports both `app` and `lifespan`.

`create_app()` is a factory rather than a module-level literal because a
FastAPI app's middleware stack is fixed once built, so a test cannot vary
`CORS_ORIGINS` against a shared instance. The factory is the smallest change
that makes the allowlist testable at all.

The static mount and SPA catch-all go away: Vercel serves the SPA now, and
`vercel.json` (Task 8) takes over the fallback rewrite. `test_spa.py` goes with
them — with no mount, its only assertion duplicates `test_health.py`. Per
CLAUDE.md, remove upstream rather than keep an exception around.

`auth/routes.py` is **not** modified. `_set_cookie` already sets no `domain`,
and the new test is a regression guard so nobody "helpfully" adds one: a
host-only cookie on `api.<domain>` is already delivered by `fetch` from
`<domain>` (they are same-site, so `SameSite=Lax` permits it), while a
`Domain=.<domain>` cookie would *widen* scope and attach the session token to
every static asset request on the Vercel origin.

- [ ] **Step 1: Write the failing tests**

```python
# apps/api/tests/test_cors.py
import httpx
import pytest
from httpx import ASGITransport

from lewis_api.config import get_settings
from lewis_api.main import create_app

ALLOWED = "https://app.example.com"


@pytest.fixture
async def cors_client(monkeypatch):
    """An app built with exactly one allowed origin.

    `create_app` reads settings once, so the environment has to be set before
    the app is built — hence a fresh app per test rather than the shared one.
    """
    monkeypatch.setenv("CORS_ORIGINS", ALLOWED)
    get_settings.cache_clear()
    transport = ASGITransport(app=create_app())
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c
    get_settings.cache_clear()


async def test_preflight_from_the_allowed_origin_is_accepted(cors_client):
    resp = await cors_client.options(
        "/api/auth/login",
        headers={
            "Origin": ALLOWED,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "content-type",
        },
    )
    assert resp.status_code == 200
    assert resp.headers["access-control-allow-origin"] == ALLOWED
    # Without this the browser drops the session cookie on every API call.
    assert resp.headers["access-control-allow-credentials"] == "true"


async def test_preflight_from_any_other_origin_is_rejected(cors_client):
    resp = await cors_client.options(
        "/api/auth/login",
        headers={
            "Origin": "https://evil.example.com",
            "Access-Control-Request-Method": "POST",
        },
    )
    assert resp.status_code == 400
    # The absent header is the part the browser actually enforces.
    assert "access-control-allow-origin" not in resp.headers


async def test_no_cors_headers_when_cors_origins_is_unset(monkeypatch):
    """Local development is same-origin through the Vite proxy — the middleware
    should not be installed at all."""
    monkeypatch.setenv("CORS_ORIGINS", "")
    get_settings.cache_clear()
    transport = ASGITransport(app=create_app())
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        resp = await c.get("/api/health", headers={"Origin": ALLOWED})
    get_settings.cache_clear()
    assert resp.status_code == 200
    assert "access-control-allow-origin" not in resp.headers
```

Append to `apps/api/tests/test_auth.py`:

```python
async def test_session_cookie_is_host_only(client):
    resp = await client.post(
        "/api/auth/signup", json={"email": "host@only.com", "password": "hunter2"}
    )
    assert resp.status_code == 201
    set_cookie = resp.headers["set-cookie"].lower()
    # No Domain attribute, deliberately. The cookie stays scoped to the API
    # host, so the session token never rides along to the SPA origin.
    assert "domain=" not in set_cookie
    assert "httponly" in set_cookie
    assert "samesite=lax" in set_cookie
```

- [ ] **Step 2: Run the tests to verify they fail**

```bash
cd apps/api
uv run pytest tests/test_cors.py tests/test_auth.py -v
```

Expected: `tests/test_cors.py` fails at collection with
`ImportError: cannot import name 'create_app' from 'lewis_api.main'`.
`test_session_cookie_is_host_only` already passes — it is a regression guard,
not a driver for new behavior.

- [ ] **Step 3: Rewrite `main.py`**

```python
# apps/api/lewis_api/main.py
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from langgraph.checkpoint.memory import MemorySaver

from lewis_api.agent.graph import build_graph
from lewis_api.agent.llm import AnthropicLLM
from lewis_api.agent.tracing import init_langfuse, shutdown_langfuse
from lewis_api.auth.routes import router as auth_router
from lewis_api.chat.routes import router as chat_router
from lewis_api.config import get_settings
from lewis_api.db.base import async_session_maker
from lewis_api.jobs.routes import router as jobs_router
from lewis_api.profile.routes import router as profile_router


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    init_langfuse()

    # MemorySaver keeps this minimal for v1; swap for AsyncPostgresSaver to
    # persist clarify state across restarts (see docs/superpowers plan notes).
    app.state.agent_graph = build_graph(
        AnthropicLLM(), async_session_maker, MemorySaver()
    )
    yield
    shutdown_langfuse()


def create_app() -> FastAPI:
    """Build the app from the current settings.

    A factory, not a module-level literal: a FastAPI app's middleware stack is
    fixed once built, so this is what lets tests vary CORS_ORIGINS.
    """
    app = FastAPI(title="Lewis API", lifespan=lifespan)

    origins = get_settings().cors_origins
    if origins:
        # An explicit allowlist, never a wildcard — a wildcard is invalid
        # alongside allow_credentials, and credentials are the whole point.
        app.add_middleware(
            CORSMiddleware,
            allow_origins=origins,
            allow_credentials=True,
            allow_methods=["*"],
            allow_headers=["*"],
        )

    app.include_router(auth_router)
    app.include_router(profile_router)
    app.include_router(jobs_router)
    app.include_router(chat_router)

    @app.get("/api/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    return app


app = create_app()
```

The static mount, the SPA catch-all, and the `Path` / `FileResponse` /
`StaticFiles` imports that fed them are all gone.

- [ ] **Step 4: Delete the obsolete SPA test**

```bash
git rm apps/api/tests/test_spa.py
```

- [ ] **Step 5: Run the tests to verify they pass**

```bash
cd apps/api
uv run pytest tests/test_cors.py tests/test_auth.py tests/test_main.py tests/test_health.py -v
```

Expected: PASS. `test_main.py`'s `lifespan` test still passes — `create_app`
did not change how `lifespan` is registered.

- [ ] **Step 6: Run the full backend suite**

```bash
uv run pytest -q
```

Expected: `230 passed` (227 from Task 5, minus 1 deleted `test_spa`, plus 3
CORS tests, plus 1 cookie test).

- [ ] **Step 7: Format, lint, commit**

```bash
cd apps/api
uv run black lewis_api/main.py tests/test_cors.py tests/test_auth.py
uv run ruff check .
cd ..
git add apps/api/lewis_api/main.py apps/api/tests/
git commit -m "feat: CORS middleware behind an explicit allowlist; drop the SPA static mount"
```

---

## Task 7: One Dockerfile, reproducible, honoring `$PORT`

**Files:**
- Modify: `apps/api/Dockerfile`
- Create: `apps/api/.dockerignore`
- Delete: `Dockerfile` (repo root)
- Modify: `README.md` (the "In production…" paragraph, currently around line 156)

**Interfaces:**
- Consumes: nothing from earlier tasks.
- Produces: an image that serves on `$PORT` (default `8000`) and answers
  `GET /api/health` with `{"status": "ok"}`. Task 9 configures Railway to build
  it with Root Directory `apps/api`.

Four fixes, each load-bearing:

- **Copy `uv.lock` by name.** A glob silently tolerates its absence — which is
  exactly how the root Dockerfile's missing pnpm lockfile went unnoticed. With
  an explicit `COPY`, a missing lockfile fails the build, and the Task 3
  `docker` job runs that build on every PR.
- **Split the dependency layer from the project layer.**
  `uv sync --no-install-project` before `COPY . .` is both the correct
  layer-caching order and what makes `uv sync` viable with only
  `pyproject.toml` and `uv.lock` present.
- **`$PORT`.** The current `CMD` is exec-form with `--port 8000` hardcoded.
  Railway injects `$PORT` and routes to it, and exec form performs no shell
  expansion, so `${PORT}` would arrive as a literal string. `sh -c` gives the
  expansion; `exec` keeps uvicorn as PID 1 so it still receives `SIGTERM`; and
  `${PORT:-8000}` keeps `docker run` and local use unchanged.
- **A `.dockerignore`.** Not in the spec, but verified necessary: without it
  `COPY . .` ships the host's 172 MB macOS `.venv` into the image, clobbering
  the Linux virtualenv built one layer earlier and forcing `uv run` to repair
  it at every container boot. Adding it took the image from **795 MB to
  482 MB**.

`uv run --no-sync` is used in the `CMD` for the same reason: the environment is
already correct when the image is built, and a container boot should not be
mutating it.

The root `Dockerfile` is deleted rather than fixed. Once Vercel builds the SPA,
its `web` stage produces an artifact nobody uses, and what remains duplicates
`apps/api/Dockerfile` with a different build context.

- [ ] **Step 1: Write the `.dockerignore`**

```
# apps/api/.dockerignore
# The host virtualenv is macOS-native and would clobber the Linux one built in
# the dependency layer. Everything here is a local build artifact.
.venv/
__pycache__/
*.pyc
.pytest_cache/
.ruff_cache/
*.egg-info/
```

- [ ] **Step 2: Rewrite `apps/api/Dockerfile`**

```dockerfile
FROM python:3.12-slim
WORKDIR /app
RUN pip install --no-cache-dir uv

# Dependencies in their own layer, so a source-only change doesn't reinstall
# them. uv.lock is copied by name, never a glob: a glob silently tolerates its
# absence and quietly resolves dependencies fresh on every build.
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project

COPY . .
RUN uv sync --locked --no-dev

# `sh -c` because Railway injects $PORT and exec form performs no variable
# expansion; `exec` keeps uvicorn as PID 1 so it still receives SIGTERM. The
# :-8000 default keeps `docker run` and local use unchanged. --no-sync because
# the environment is already correct — a container boot shouldn't mutate it.
CMD ["sh", "-c", "exec uv run --no-sync uvicorn lewis_api.main:app --host 0.0.0.0 --port ${PORT:-8000}"]
```

- [ ] **Step 3: Delete the root Dockerfile**

```bash
git rm Dockerfile
```

- [ ] **Step 4: Build the image**

```bash
docker build -t lewis-api:local apps/api
```

Expected: the build succeeds. Then confirm the `.dockerignore` did its job:

```bash
docker images --format '{{.Repository}}:{{.Tag}} {{.Size}}' | grep lewis-api
```

Expected: roughly **480 MB**. If it is near 800 MB, the `.dockerignore` is not
being picked up — it must sit at `apps/api/.dockerignore`, beside the
Dockerfile, because `apps/api` is the build context.

- [ ] **Step 5: Verify `$PORT` is honored and the app actually boots**

```bash
docker run -d --name lewis-port-check -e PORT=9222 -p 9222:9222 lewis-api:local
sleep 8
curl -s http://localhost:9222/api/health
docker logs lewis-port-check | tail -5
docker rm -f lewis-port-check
```

Expected: `{"status": "ok"}`, and the logs show
`Uvicorn running on http://0.0.0.0:9222`.

This step is the one that catches the `config.py` `_ROOT_ENV` crash if Task 5
was skipped or reverted — without it the container exits immediately with
`IndexError: 3` from `pathlib`.

- [ ] **Step 6: Verify the lockfile guard is real**

```bash
mv apps/api/uv.lock /tmp/uv.lock.bak
docker build -t lewis-api:should-fail apps/api ; echo "exit=$?"
mv /tmp/uv.lock.bak apps/api/uv.lock
```

Expected: the build **fails** on the `COPY pyproject.toml uv.lock ./` line.
That failure is the whole point of the explicit copy — confirm you see it, then
restore the lockfile.

- [ ] **Step 7: Fix the stale README paragraph**

Replace the "In production the built `apps/web/dist` is served by FastAPI
(single origin), so the whole app runs from one service. The root `Dockerfile`
builds the web app and copies it into the API image." paragraph with:

```markdown
In production the SPA and the API are deployed separately: Vercel serves the
built `apps/web/dist` as static files, and Railway runs the API image built
from [`apps/api/Dockerfile`](apps/api/Dockerfile). Both live under one
registrable domain, so they are cross-origin but same-site and the session
cookie keeps working. Local development is unchanged — the Vite proxy makes
the dev loop same-origin.
```

Also change `pnpm build  # outputs dist/ (served by FastAPI in prod)` to
`pnpm build  # outputs dist/ (deployed by Vercel in prod)`.

- [ ] **Step 8: Confirm the backend suite is unaffected, then commit**

```bash
cd apps/api && uv run pytest -q && uv run ruff check . && uv run black --check . && cd ..
git add apps/api/Dockerfile apps/api/.dockerignore README.md
git commit -m "fix: one reproducible API image — explicit uv.lock, split layers, \$PORT"
```

Expected: `230 passed`, ruff and black clean.

---

# Phase 3 — Frontend

Pure code. Independent of Phase 2 — these can run in parallel.

## Task 8: SPA learns its API origin from `VITE_API_URL`

**Files:**
- Modify: `apps/web/src/api.ts:1`
- Modify: `apps/web/src/lib/sse.ts:26`
- Modify: `apps/web/src/api.test.ts`
- Modify: `apps/web/src/lib/sse.test.ts`
- Create: `apps/web/src/vite-env.d.ts`
- Create: `vercel.json` (repo root)

**Interfaces:**
- Consumes: nothing.
- Produces: `export const BASE: string` from `apps/web/src/api.ts` —
  `"/api"` when `VITE_API_URL` is unset, `"<origin>/api"` when it is set.
  `sse.ts` imports it.

**`VITE_API_URL` is the API *origin*, and the `/api` prefix is appended in
code.** The spec writes the expression as
`import.meta.env.VITE_API_URL ?? "/api"` and separately fixes
`VITE_API_URL=https://api.talkwithlewis.com`. Those two cannot both hold: every
route is under `/api`, so that expression would produce
`https://api.talkwithlewis.com/auth/me` and 404. Appending the prefix in code
preserves the spec's variable value exactly, and reads more honestly —
the variable names a host, not a path.

`vite-env.d.ts` is required because `apps/web/tsconfig.json` lists `types`
explicitly and does not include `vite/client`, so `import.meta.env` is
untyped and `tsc --noEmit` would fail. A triple-slash reference resolves
regardless of the `types` array.

With `VITE_API_URL` unset, `BASE` is `/api` and the existing Vite proxy handles
it — **local development is unchanged** and the split does not leak into the
dev loop.

- [ ] **Step 1: Write the failing tests**

Append to `apps/web/src/api.test.ts`:

```ts
describe("BASE", () => {
  // BASE is computed at module load, so each case needs a fresh module.
  it("falls back to /api when VITE_API_URL is unset", async () => {
    vi.resetModules();
    vi.stubEnv("VITE_API_URL", undefined as unknown as string);
    const { BASE } = await import("./api");
    expect(BASE).toBe("/api");
    vi.unstubAllEnvs();
  });

  it("is absolute when VITE_API_URL is set", async () => {
    vi.resetModules();
    vi.stubEnv("VITE_API_URL", "https://api.example.com");
    const { BASE } = await import("./api");
    expect(BASE).toBe("https://api.example.com/api");
    vi.unstubAllEnvs();
  });
});
```

Change the first line of `apps/web/src/lib/sse.test.ts` to import `vi`:

```ts
import { describe, expect, it, vi } from "vitest";
```

and append:

```ts
describe("streamChat", () => {
  it("posts to the configured API base", async () => {
    vi.resetModules();
    vi.stubEnv("VITE_API_URL", "https://api.example.com");
    const fetchMock = vi.fn(async () => new Response(null, { status: 500 }));
    vi.stubGlobal("fetch", fetchMock);
    const { streamChat } = await import("./sse");
    await expect(
      streamChat({ message: "hi", conversation_id: "c1" }, () => {}),
    ).rejects.toThrow("chat 500");
    expect(fetchMock).toHaveBeenCalledWith(
      "https://api.example.com/api/chat",
      expect.objectContaining({ credentials: "include" }),
    );
    vi.unstubAllGlobals();
    vi.unstubAllEnvs();
  });
});
```

- [ ] **Step 2: Run the tests to verify they fail**

```bash
pnpm --filter lewis-web test
```

Expected: FAIL — `api.ts` has no export named `BASE`, and `streamChat` still
calls the hardcoded `"/api/chat"`.

- [ ] **Step 3: Type `import.meta.env`**

```ts
// apps/web/src/vite-env.d.ts
/// <reference types="vite/client" />

interface ImportMetaEnv {
  /** API origin in production. Unset locally, where the Vite proxy handles /api. */
  readonly VITE_API_URL?: string;
}
```

- [ ] **Step 4: Derive `BASE` in `api.ts`**

Replace line 1 (`const BASE = "/api";`) with:

```ts
// VITE_API_URL is the API *origin* — empty locally, where the Vite proxy makes
// the dev loop same-origin. Every route lives under /api, so the prefix is
// appended here rather than baked into the deployed variable.
export const BASE = (import.meta.env.VITE_API_URL ?? "") + "/api";
```

Nothing else in the file changes — every method already builds on `BASE`.

- [ ] **Step 5: Use the shared base in `sse.ts`**

Add the import above the existing type import:

```ts
import { BASE } from "../api";
import type { ChatEvent } from "../types";
```

and replace `const res = await fetch("/api/chat", {` with:

```ts
  const res = await fetch(`${BASE}/chat`, {
```

- [ ] **Step 6: Add the Vercel SPA rewrite**

Create `vercel.json` at the **repo root** (not in `apps/web`) with exactly:

```json
{
  "rewrites": [{ "source": "/(.*)", "destination": "/index.html" }]
}
```

Vercel matches the filesystem before applying rewrites, so real assets under
`/assets/…` are still served directly and only unmatched paths fall through to
`index.html`. This takes over the job the FastAPI catch-all did before Task 6
removed it.

- [ ] **Step 7: Run the tests, typecheck, and build**

```bash
pnpm --filter lewis-web test
pnpm --filter lewis-web typecheck
pnpm --filter lewis-web build
```

Expected: `Tests  42 passed (42)` (39 baseline + 3 new), typecheck silent,
build succeeds.

- [ ] **Step 8: Verify local development still works same-origin**

```bash
docker compose up -d db
# terminal 1
cd apps/api && uv run uvicorn lewis_api.main:app --reload
# terminal 2
pnpm --filter lewis-web dev
```

Open `http://localhost:5173`, sign up, and confirm the network tab shows
requests to `http://localhost:5173/api/...` — relative, proxied, same-origin.
Stop both when confirmed.

- [ ] **Step 9: Commit**

```bash
git add apps/web/src/api.ts apps/web/src/lib/sse.ts apps/web/src/vite-env.d.ts \
        apps/web/src/api.test.ts apps/web/src/lib/sse.test.ts vercel.json
git commit -m "feat: SPA resolves its API origin from VITE_API_URL; add Vercel SPA rewrite"
```

---

# Phase 4 — Platform configuration and end-to-end verification

**This phase is blocked on things only the user can do:** DNS records at the
registrar for `talkwithlewis.com`, a Railway account, and a Vercel account. An
agent can prepare the values and run the verification `curl`s, but cannot click
through either dashboard.

**First-deploy ordering matters.** `CORS_ORIGINS` needs the Vercel domain and
`VITE_API_URL` needs the Railway domain — a circular dependency. Task 9 and
Task 10 provision both services on their platform-generated hostnames; Task 11
attaches the custom domains, sets the variables, and redeploys. Skipping
straight to the final state lands in a broken intermediate that looks like a
real bug.

Phases 2 and 3 must be merged to `main` before starting here, because both
platforms deploy from `main`.

## Task 9: Railway — Postgres, API service, migrations, spend limit [MANUAL]

**Files:** none. Railway dashboard only.

**Interfaces:**
- Consumes: `apps/api/Dockerfile` (Task 7), the `database_url` normalizer
  (Task 5).
- Produces: a Railway service hostname (`<something>.up.railway.app`) that
  Task 10 does **not** need, but Task 11 uses as the CNAME target.

- [ ] **Step 1: [VERIFY AGAINST DOCS] Confirm three platform details**

These change often enough that the spec explicitly refuses to be the source of
truth. Confirm in Railway's current docs before configuring:

1. Whether a **pre-deploy command** is available on the chosen plan.
2. The exact **internal vs public database variable names** (something like
   `DATABASE_URL` vs `DATABASE_PRIVATE_URL` — do not guess).
3. That the private network is **IPv6-only** and
   `postgres.railway.internal` resolves AAAA. This is the usual cause of
   "works publicly, times out privately."

- [ ] **Step 2: [MANUAL] Create the project and the Postgres service**

New Railway project → add a **Postgres** database service. Note its region;
the API service must be in the **same project and region** so queries travel
the private network and incur no egress.

- [ ] **Step 3: [MANUAL] Set a spend limit**

Railway billing is usage-based (vCPU, memory, egress), not a flat instance fee.
Set a project spend limit **before** the first deploy.

- [ ] **Step 4: [MANUAL] Add the API service from GitHub, configured explicitly**

Deploy from the `briceparrott1/Lewis` repo, watching `main`. Then override
autodetect — it guesses wrong here. A service that auto-names itself
`lewis-web` is the tell that Railway found `apps/web/package.json` and picked a
Node builder.

- **Root Directory:** `apps/api`
- **Builder:** `Dockerfile`
- **Dockerfile Path:** `Dockerfile`
- **Health check path:** `/api/health`

Root Directory does double duty: it sets the build context that
`apps/api/Dockerfile` depends on (`COPY pyproject.toml uv.lock ./`,
`COPY . .`), and it scopes rebuilds so frontend-only commits stop redeploying
the API.

- [ ] **Step 5: [MANUAL] Set the service variables**

| Variable | Value |
|---|---|
| `DATABASE_URL` | reference the Postgres service's **internal/private** URL variable (name confirmed in Step 1) |
| `JWT_SECRET` | **freshly generated** — `python3 -c "import secrets; print(secrets.token_urlsafe(48))"`. Never the local development value. |
| `ANTHROPIC_API_KEY` | the production key |
| `COOKIE_SECURE` | `true` |
| `MAX_RESULTS` | `7` |
| `AGENT_MODEL` | `claude-haiku-4-5-20251001` |
| `LANGFUSE_PUBLIC_KEY` / `LANGFUSE_SECRET_KEY` / `LANGFUSE_HOST` | optional |

`CORS_ORIGINS` is **deliberately left unset for now** — the Vercel domain does
not exist yet. Task 11 sets it.

`Settings` uses `extra="ignore"`, so a typo here is silently discarded rather
than raising at boot. Re-read each name before saving.

- [ ] **Step 6: [MANUAL] Set the pre-deploy command**

```
uv run --no-sync alembic upgrade head
```

Pre-deploy, **never** in the container entrypoint. In the entrypoint,
migrations run on every instance boot: with more than one instance they race,
boot couples to migration time, and a bad migration crash-loops every instance
at once. As a pre-deploy step they run exactly once, and failure aborts the
deploy while the old version keeps serving — a broken migration becomes a
failed deploy, not an outage.

The corollary, which constrains every future migration: because pre-deploy
migrations run **while the old code still serves traffic**, every migration
must be backward compatible with the currently-deployed code. Expand/contract:
add a nullable column → deploy code that writes it → backfill → tighten the
constraint in a later migration.

- [ ] **Step 7: Deploy and verify the platform hostname answers**

Trigger a deploy and wait for the health check to pass. Then, substituting the
generated hostname:

```bash
curl -s https://<service>.up.railway.app/api/health
```

Expected: `{"status": "ok"}`

If the container exits immediately, check the logs for `IndexError` from
`pathlib` — that is the `config.py` `_ROOT_ENV` bug from Task 5 and means the
deployed commit predates it.

- [ ] **Step 8: Record the hostname**

Note the generated `*.up.railway.app` hostname. Task 11 needs it as the CNAME
target for `api.talkwithlewis.com`.

---

## Task 10: Vercel — SPA from the repo root [MANUAL]

**Files:** none. Vercel dashboard only.

**Interfaces:**
- Consumes: `vercel.json` and the `VITE_API_URL` handling (Task 8).
- Produces: a Vercel project deploying `main`.

- [ ] **Step 1: [VERIFY AGAINST DOCS] Confirm current Vercel pricing**

Confirm the Hobby/Pro limits and pricing before connecting the project.

- [ ] **Step 2: [MANUAL] Import the repo, configured explicitly**

Import `briceparrott1/Lewis`. Autodetect guesses `apps/web`, which is **wrong**
— pointing the root directory there would run `pnpm install` where there is no
lockfile and break `--frozen-lockfile`.

- **Root Directory:** the **repo root** (leave it empty / `./`)
- **Framework Preset:** Vite (or Other)
- **Install Command:** `pnpm install --frozen-lockfile`
- **Build Command:** `pnpm --filter lewis-web build`
- **Output Directory:** `apps/web/dist`

- [ ] **Step 3: [MANUAL] Do not set `VITE_API_URL` yet**

The Railway custom domain does not exist until Task 11. Leaving it unset now
means the first deploy's SPA calls relative `/api/...`, which 404s against
Vercel — expected, and fixed in Task 11.

- [ ] **Step 4: Deploy and verify the build and the SPA fallback**

Trigger a deploy, then against the generated `*.vercel.app` hostname:

```bash
curl -s -o /dev/null -w '%{http_code}\n' https://<project>.vercel.app/
curl -s -o /dev/null -w '%{http_code}\n' https://<project>.vercel.app/saved
```

Expected: `200` for both. The second one is the `vercel.json` rewrite doing its
job — a deep link into a client-side route must not 404.

- [ ] **Step 5: Note the preview-deploy limitation**

Vercel previews get `*.vercel.app` hostnames, which are cross-**site** from
`talkwithlewis.com`. They will not receive the auth cookie, and CORS will
reject them against the production API. **Previews verify build and layout
only — authenticated flows will not work in a preview.** The upgrade path is
Vercel custom preview domains (wildcard subdomains under the real domain),
which makes previews same-site. Not in scope here.

---

## Task 11: DNS, custom domains, and the variables that close the loop [MANUAL]

**Files:** none. Registrar DNS + both dashboards.

**Interfaces:**
- Consumes: the Railway hostname (Task 9 Step 8) and the Vercel project
  (Task 10).
- Produces: `https://talkwithlewis.com` and `https://api.talkwithlewis.com`,
  both on Let's Encrypt certificates, with CORS and `VITE_API_URL` pointing at
  each other.

The order below is the whole point of this task. `CORS_ORIGINS` needs the
Vercel domain and `VITE_API_URL` needs the Railway domain, so both custom
domains must be attached **before** either variable is set.

- [ ] **Step 1: [MANUAL] Attach `api.talkwithlewis.com` in Railway**

Railway → API service → Settings → Networking → Custom Domain →
`api.talkwithlewis.com`. Railway shows a CNAME target.

- [ ] **Step 2: [MANUAL] Attach `talkwithlewis.com` and `www` in Vercel**

Vercel → project → Settings → Domains → add `talkwithlewis.com` and
`www.talkwithlewis.com`, with `www` configured to **redirect to the apex**.
Vercel shows the required apex record.

- [ ] **Step 3: [MANUAL] Create the DNS records at the registrar**

| Record | Type | Value |
|---|---|---|
| `talkwithlewis.com` (apex) | as Vercel instructs (A or ALIAS/ANAME) | the value Vercel showed |
| `www` | CNAME | the value Vercel showed |
| `api` | CNAME | the Railway target from Step 1 |

- [ ] **Step 4: Wait for resolution and certificates**

```bash
dig +short talkwithlewis.com
dig +short api.talkwithlewis.com
```

Both platforms provision Let's Encrypt certificates automatically once the
records resolve. Wait until both dashboards show the domains as verified with
valid certificates before continuing — setting variables against an
unprovisioned domain produces confusing failures.

- [ ] **Step 5: [MANUAL] Set `CORS_ORIGINS` in Railway and redeploy**

```
CORS_ORIGINS=https://talkwithlewis.com
```

Then redeploy the API service.

- [ ] **Step 6: [MANUAL] Set `VITE_API_URL` in Vercel and redeploy**

```
VITE_API_URL=https://api.talkwithlewis.com
```

Scope it to **Production only**. Note the value has **no** trailing `/api` —
Task 8 appends that prefix in code.

Vite inlines env vars at build time, so this requires a **new build**, not just
a restart. Redeploy with the cache disabled if the value does not take effect.

- [ ] **Step 7: Confirm the loop is closed**

```bash
curl -s https://api.talkwithlewis.com/api/health
curl -s -o /dev/null -w '%{http_code}\n' https://talkwithlewis.com/

# The bundle filename is content-hashed, so read it out of the page first.
BUNDLE=$(curl -s https://talkwithlewis.com/ | grep -o '/assets/index-[^"]*\.js' | head -1)
curl -s "https://talkwithlewis.com${BUNDLE}" | grep -c 'api\.talkwithlewis\.com'
```

Expected: `{"status": "ok"}`, `200`, and a grep count of at least `1`. That last
one is the real check — Vite inlines `VITE_API_URL` at build time, so finding
the API hostname inside the shipped bundle is the only proof the Vercel build
actually picked the variable up. A `0` means the redeploy reused a cached
build; redeploy with the cache disabled.

---

## Task 12: End-to-end verification [MANUAL — browser required]

**Files:** none.

**Interfaces:**
- Consumes: everything above.
- Produces: the go/no-go signal for this whole plan.

Run these **in order**. Step 6 is the one not to skip: buffered SSE passes every
automated test and only manifests in a browser.

- [ ] **Step 1: CI is green on the PR**

```bash
gh pr checks
```

Expected: `api`, `web`, `docker` all passing.

- [ ] **Step 2: The API answers on its custom domain**

```bash
curl -s https://api.talkwithlewis.com/api/health
```

Expected: `{"status": "ok"}`

- [ ] **Step 3: [MANUAL] Sign up through the SPA**

Load `https://talkwithlewis.com` in a browser and complete signup.

- [ ] **Step 4: [MANUAL] Inspect the `Set-Cookie` header**

In DevTools → Network → the signup response, confirm `Set-Cookie` carries
`Secure`, `HttpOnly`, `SameSite=Lax`, and **no `Domain` attribute**.

A `Domain` attribute here means someone reintroduced `cookie_domain` against
the design decision — the cookie must stay host-only.

- [ ] **Step 5: [MANUAL] The cookie rides a subsequent cross-origin XHR**

Confirm `GET https://api.talkwithlewis.com/api/auth/me` returns 200 with the
user, and that DevTools shows the cookie on the request. This is the whole
same-site argument paying off.

- [ ] **Step 6: [MANUAL] `/api/chat` streams incrementally**

Send a chat message. In DevTools → Network → the `/api/chat` request, watch the
response body grow **progressively**. If the whole response lands at once,
something is buffering SSE and the deploy is not done.

- [ ] **Step 7: A disallowed origin fails preflight**

```bash
curl -s -o /dev/null -D - -X OPTIONS https://api.talkwithlewis.com/api/auth/login \
  -H "Origin: https://evil.example.com" \
  -H "Access-Control-Request-Method: POST" | grep -i "^HTTP/\|access-control-allow-origin"
```

Expected: a `400`, and **no** `access-control-allow-origin` header. Compare
against the allowed origin, which should return `200` with the header present:

```bash
curl -s -o /dev/null -D - -X OPTIONS https://api.talkwithlewis.com/api/auth/login \
  -H "Origin: https://talkwithlewis.com" \
  -H "Access-Control-Request-Method: POST" | grep -i "^HTTP/\|access-control-allow"
```

- [ ] **Step 8: Confirm rollback is available**

In both dashboards, confirm a previous deployment is listed and redeployable.
Note the asymmetry for the record: **migrations do not roll back this way.**
That is why expand/contract is load-bearing rather than ceremony — if every
migration is additive, rolling code back is always safe because the new columns
are merely unused. Violate it once and instant rollback stops being instant.

---

## Task 13: Documentation

**Files:**
- Modify: `README.md`
- Modify: `status.md`

**Interfaces:**
- Consumes: the verified deployment from Task 12.
- Produces: nothing downstream.

Pure code — no external dependency, though it should land after Task 12 so it
describes what is actually true.

- [ ] **Step 1: Add a Deployment section to `README.md`**

Insert after the Frontend section:

```markdown
## Deployment

Two artifacts, one registrable domain:

| | Platform | Hostname | Built from |
|---|---|---|---|
| SPA | Vercel | apex | repo root, `pnpm --filter lewis-web build` → `apps/web/dist` |
| API | Railway | `api.` subdomain | `apps/api/Dockerfile`, Root Directory `apps/api` |

Both hostnames share an eTLD+1, so requests between them are cross-origin but
**same-site**: `SameSite=Lax` cookies keep working, there is no proxy hop in
front of `/api/chat`, and CORS is a static allowlist rather than a workaround.
Deploying to `*.vercel.app` + `*.up.railway.app` would be genuinely
cross-*site* and would break cookie auth in a browser-dependent way.

- **CI** — [`.github/workflows/ci.yml`](.github/workflows/ci.yml): three
  parallel jobs (`api`, `web`, `docker`) on every PR to `main`. `main` is
  protected; all three are required.
- **CD** — platform-native. Railway and Vercel each watch `main`. No deploy
  credentials live in GitHub.
- **Migrations** run as Railway's pre-deploy command
  (`uv run --no-sync alembic upgrade head`), never in the container entrypoint.
  They run while the old code still serves traffic, so **every migration must
  be backward compatible** with the deployed version — expand/contract only.
- **API changes must be additive.** The two deploys land seconds apart in
  nondeterministic order; never remove or rename a field in the same release
  that stops using it.
- **Configuration, not source.** The API learns its allowed origin from
  `CORS_ORIGINS`; the SPA learns its API host from `VITE_API_URL`
  (the origin only — the `/api` prefix is appended in code). The domain
  appears nowhere in the codebase.
- **Vercel previews are limited by design.** Preview hostnames are
  `*.vercel.app`, cross-*site* from the production domain, so they receive no
  auth cookie and fail CORS. Previews verify build and layout only.
```

- [ ] **Step 2: Rewrite the deployment section of `status.md`**

Replace the "🔴 Known Gaps (Blockers) → 1. Deployment Blockers" section — every
item in it is now closed — with a completed entry for this work, following the
file's existing format:

- What shipped: CI (three jobs), the CORS/host-only-cookie split, one
  reproducible Dockerfile, `VITE_API_URL`, Railway + Vercel under
  `talkwithlewis.com`.
- Links to `docs/superpowers/specs/2026-08-10-deploy-and-cicd-design.md` and
  this plan.
- Verification: the eight steps of Task 12, with results.
- Two things worth not re-litigating, both discovered during implementation and
  not in the spec: the `config.py` `_ROOT_ENV` `IndexError` that made the
  container unbootable, and the `apps/api/.dockerignore` without which the
  host's macOS `.venv` clobbers the image's Linux one (795 MB → 482 MB).
- Carry forward the still-open follow-ups already listed in `status.md` (the
  `conftest.py` shared-database race, `seniority.filter_by_seniority` dead
  code, unrendered match scores, the untagged remainder of the corpus).

- [ ] **Step 3: Commit**

```bash
git add README.md status.md
git commit -m "docs: deployment topology, CI/CD, and migration constraints"
```

---

## Appendix — verified facts

Everything below was checked against this repo while writing the plan, not
inferred. Do not re-derive; do verify anything you intend to contradict.

| Claim | How it was verified |
|---|---|
| `pnpm install --frozen-lockfile` works from the repo root and only from there | Fresh clone, `pnpm install --frozen-lockfile` → "Lockfile is up to date", 201 packages |
| `pnpm --filter lewis-web typecheck / test / build` all work from the root | Run in that clone: typecheck silent, `39 passed`, build wrote `dist/` |
| Baseline backend suite | `uv run pytest -q` → `221 passed` |
| `uv sync --locked` succeeds today | Run in `apps/api` |
| Today's `apps/api/Dockerfile` builds green | `docker build apps/api` succeeds, so the Task 3 `docker` job can land before Task 7 |
| `NoDecode` is **required** for a comma-separated `CORS_ORIGINS` | Plain `list[str]` + `mode="before"` validator raises `SettingsError` from `EnvSettingsSource`; with `NoDecode` it parses |
| Disallowed CORS preflight → `400`, no `access-control-allow-origin` | Starlette 1.4.1 / FastAPI 0.141.1, exercised over `ASGITransport` |
| `config.py`'s `parents[3]` crashes in the container | `IndexError: 3` from `pathlib`, uvicorn never starts |
| The `.dockerignore` is necessary | Without it the image is 795 MB; with it, 482 MB |
| The repaired Dockerfile honors `$PORT` | `docker run -e PORT=9222` → `{"status": "ok"}` on 9222 |
| `vi.stubEnv` + `vi.resetModules()` + dynamic import re-evaluates `BASE` | Both frontend tests pass; suite goes 39 → 42 |
| `pnpm` in local use is `11.20.0`, Node `22.22.0`, lockfile `9.0` | `pnpm --version`, `node --version`, lockfile header |

## Judgment calls made against the spec

Three places where the spec was ambiguous or, followed literally, would not
work:

1. **`VITE_API_URL` is the API origin; `/api` is appended in code.** The spec
   gives both `BASE = import.meta.env.VITE_API_URL ?? "/api"` and
   `VITE_API_URL=https://api.talkwithlewis.com`. Together those produce
   `https://api.talkwithlewis.com/auth/me`, which 404s — every route is under
   `/api`. Task 8 keeps the spec's variable value and appends the prefix.
2. **`pnpm/action-setup@v4` with a pinned version, not bare `corepack enable`.**
   With no root `package.json` there is no `packageManager` field, so corepack
   would resolve whatever version it bundles — unpinned resolution, which is
   the class of bug this spec exists to eliminate.
3. **Two fixes the spec does not mention, both required for the container to
   boot at all:** the `config.py` `_ROOT_ENV` `IndexError` (Task 5) and
   `apps/api/.dockerignore` (Task 7). Both are additions, not contradictions.
