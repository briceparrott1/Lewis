# Job Matching Redesign Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace the live-fetch + LLM-ranking pipeline with a DB-backed job corpus, a shared taxonomy, and a deterministic matcher, and rework the LangGraph agent into a recruiter-like conversational surface over that matcher.

**Architecture:** Three narrow, schema-constrained LLM calls project job postings, the user's resume, and the conversation into one shared taxonomy. Everything between those projections is plain Python and SQL: hard filters in a `WHERE` clause, a weighted score over facet overlap, then the existing seniority and diversity caps. The graph's router classifies each turn into a closed intent enum and dispatches deterministically.

**Tech Stack:** Python 3.12, FastAPI, async SQLAlchemy 2.0 + asyncpg, Alembic, LangGraph, Anthropic SDK (Haiku 4.5, Batch API for bulk tagging), pytest + pytest-asyncio.

**Spec:** [docs/superpowers/specs/2026-08-09-job-matching-redesign-design.md](../specs/2026-08-09-job-matching-redesign-design.md)

## Global Constraints

- All commands run from `apps/api/`. Tests: `uv run pytest <path> -v`.
- Python 3.12. Black line-length 88, `target-version = py312`. Ruff must pass.
  Verify with `uv run black --check .` and `uv run ruff check .`.
- Alembic migrations are excluded from black/ruff — do not reformat them.
- **Mock every LLM call in tests.** The project runs on a tight API budget
  (~$18 remaining). No task's test suite may make a live Anthropic call. Use
  the `FakeLLM` pattern from `tests/agent/test_rank.py`.
- Model comes from `get_settings().agent_model` (default
  `claude-haiku-4-5-20251001`). Never hardcode a model ID.
- DB tests use the existing `db_session` fixture from `tests/conftest.py`,
  which needs a running local Postgres (`docker compose up -d`).
- Taxonomy values are a closed vocabulary. Any code that emits a facet value
  must import it from `lewis_api/agent/taxonomy.py` — never a string literal.
- Commit after every task. Conventional-commit prefixes (`feat:`, `refactor:`,
  `test:`, `chore:`).

## File Structure

**Created:**
- `lewis_api/agent/taxonomy.py` — enums, skill vocabulary, `TAXONOMY_VERSION`
- `lewis_api/agent/prefs_model.py` — strength-carrying preference type + fingerprint
- `lewis_api/jobs_db/__init__.py`
- `lewis_api/jobs_db/repository.py` — upsert, sweep-close, candidate query
- `lewis_api/jobs_db/normalize.py` — posting → row
- `lewis_api/ingest/__init__.py`
- `lewis_api/ingest/tagger.py` — Batch-API job tagger
- `lewis_api/ingest/pipeline.py` — `ingest_boards()`
- `lewis_api/agent/experience.py` — resume → structured experience
- `lewis_api/agent/classify.py` — intent + prefs, one call
- `lewis_api/agent/matcher/__init__.py`
- `lewis_api/agent/matcher/score.py` — scorer + match records
- `lewis_api/agent/matcher/run.py` — `match()` entry point
- `lewis_api/agent/routing.py` — completeness + route function
- `scripts/seed_jobs.py` — one-off seed runner
- `tests/fixtures/tagged_jobs.json` — committed golden corpus

**Modified:**
- `lewis_api/db/models.py` — `Company`, `Job`; extend `UserProfile`, `ServedJob`
- `lewis_api/agent/state.py` — new `AgentState` fields
- `lewis_api/agent/graph.py` — new nodes and edges
- `lewis_api/agent/clarify.py` — four trigger reasons
- `lewis_api/agent/narrate.py` — narrate match records
- `lewis_api/chat/routes.py` — persist fingerprint + match records

**Deleted:** `lewis_api/agent/rank.py`, `lewis_api/agent/prefilter.py`, and their tests.

---

# Phase 1 — Foundation

## Task 1: Taxonomy module

**Files:**
- Create: `lewis_api/agent/taxonomy.py`
- Test: `tests/agent/test_taxonomy.py`

**Interfaces:**
- Consumes: nothing.
- Produces: `TAXONOMY_VERSION: int`, `ROLE_FAMILIES: frozenset[str]`,
  `SKILLS: frozenset[str]`, `WORK_MODES: frozenset[str]`,
  `EMPLOYMENT_TYPES: frozenset[str]`, `SENIORITY: frozenset[str]`,
  `INDUSTRIES: frozenset[str]`, and
  `job_facet_schema() -> dict` returning the JSON Schema for one tagged job.

- [ ] **Step 1: Write the failing test**

```python
# tests/agent/test_taxonomy.py
from lewis_api.agent import taxonomy


def test_version_is_a_positive_int():
    assert isinstance(taxonomy.TAXONOMY_VERSION, int)
    assert taxonomy.TAXONOMY_VERSION >= 1


def test_vocabularies_are_non_empty_and_lowercase_snake():
    for name in ("ROLE_FAMILIES", "SKILLS", "WORK_MODES", "EMPLOYMENT_TYPES"):
        values = getattr(taxonomy, name)
        assert values, f"{name} is empty"
        for v in values:
            assert v == v.lower().replace(" ", "_"), f"{name} has {v!r}"


def test_seniority_matches_existing_ladder_plus_unknown():
    from lewis_api.agent.seniority import LADDER

    assert taxonomy.SENIORITY == frozenset(LADDER) | {"unknown"}


def test_unknown_is_available_on_every_enum_facet():
    for name in ("ROLE_FAMILIES", "WORK_MODES", "EMPLOYMENT_TYPES", "INDUSTRIES"):
        assert "unknown" in getattr(taxonomy, name), name


def test_job_facet_schema_constrains_role_family_to_the_enum():
    schema = taxonomy.job_facet_schema()
    props = schema["properties"]
    assert set(props["role_family"]["enum"]) == set(taxonomy.ROLE_FAMILIES)
    assert set(props["skill_tags"]["items"]["enum"]) == set(taxonomy.SKILLS)
    assert "external_id" in schema["required"]
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/agent/test_taxonomy.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'lewis_api.agent.taxonomy'`

- [ ] **Step 3: Write minimal implementation**

```python
# lewis_api/agent/taxonomy.py
"""The shared vocabulary every extractor must emit into.

Deterministic matching only works if both sides of a comparison live in the
same vocabulary. This module is that contract: it feeds the job tagger, the
preference parser, and the resume extractor, so none of them can produce an
out-of-vocabulary value.

Bump TAXONOMY_VERSION whenever a vocabulary changes. Re-tagging is then
`WHERE taxonomy_version < TAXONOMY_VERSION`.
"""

from lewis_api.agent.seniority import LADDER

TAXONOMY_VERSION = 1

ROLE_FAMILIES = frozenset(
    {
        "backend_engineering",
        "frontend_engineering",
        "fullstack_engineering",
        "mobile_engineering",
        "infrastructure_engineering",
        "devops_sre",
        "security_engineering",
        "data_engineering",
        "data_science",
        "ml_engineering",
        "research_science",
        "qa_testing",
        "embedded_engineering",
        "hardware_engineering",
        "solutions_engineering",
        "engineering_management",
        "product_management",
        "product_design",
        "technical_writing",
        "data_analytics",
        "it_support",
        "sales",
        "marketing",
        "customer_success",
        "operations",
        "finance",
        "people_hr",
        "legal",
        "unknown",
    }
)

SKILLS = frozenset(
    {
        # languages
        "python", "javascript", "typescript", "go", "rust", "java", "kotlin",
        "swift", "ruby", "php", "c", "cpp", "csharp", "scala", "elixir", "sql",
        # frontend
        "react", "vue", "angular", "svelte", "nextjs", "css", "html",
        "react_native", "ios", "android",
        # backend / infra
        "node", "django", "flask", "fastapi", "rails", "spring", "dotnet",
        "graphql", "rest_api", "grpc", "microservices",
        "postgres", "mysql", "mongodb", "redis", "elasticsearch", "kafka",
        "aws", "gcp", "azure", "kubernetes", "docker", "terraform",
        "ci_cd", "linux", "networking",
        # data / ml
        "pytorch", "tensorflow", "pandas", "spark", "airflow", "dbt",
        "snowflake", "databricks", "llm", "nlp", "computer_vision",
        "recommender_systems", "statistics", "experimentation",
        # other
        "security", "cryptography", "embedded", "robotics", "distributed_systems",
        "performance_optimization", "accessibility", "figma", "product_analytics",
    }
)

WORK_MODES = frozenset({"onsite", "hybrid", "remote", "unknown"})

EMPLOYMENT_TYPES = frozenset(
    {"full_time", "part_time", "contract", "internship", "unknown"}
)

SENIORITY = frozenset(LADDER) | {"unknown"}

INDUSTRIES = frozenset(
    {
        "devtools", "fintech", "enterprise_saas", "cybersecurity", "ai_ml",
        "healthtech", "ecommerce", "gaming", "consumer", "hardware_robotics",
        "edtech", "climate_energy", "biotech", "logistics_supply_chain",
        "real_estate", "media_entertainment", "unknown",
    }
)


def job_facet_schema() -> dict:
    """JSON Schema for the tagger's structured output, one entry per job."""
    return {
        "type": "object",
        "properties": {
            "external_id": {"type": "string"},
            "role_family": {"type": "string", "enum": sorted(ROLE_FAMILIES)},
            "seniority": {"type": "string", "enum": sorted(SENIORITY)},
            "work_mode": {"type": "string", "enum": sorted(WORK_MODES)},
            "employment_type": {
                "type": "string",
                "enum": sorted(EMPLOYMENT_TYPES),
            },
            "skill_tags": {
                "type": "array",
                "items": {"type": "string", "enum": sorted(SKILLS)},
            },
            "location_city": {"type": ["string", "null"]},
            "location_region": {"type": ["string", "null"]},
            "location_country": {"type": ["string", "null"]},
            "comp_min": {"type": ["integer", "null"]},
            "comp_max": {"type": ["integer", "null"]},
            "years_min": {"type": ["integer", "null"]},
            "years_max": {"type": ["integer", "null"]},
            "visa_sponsorship": {"type": ["boolean", "null"]},
        },
        "required": [
            "external_id",
            "role_family",
            "seniority",
            "work_mode",
            "employment_type",
            "skill_tags",
        ],
    }
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/agent/test_taxonomy.py -v`
Expected: PASS (5 tests)

- [ ] **Step 5: Format, lint, commit**

```bash
uv run black lewis_api/agent/taxonomy.py tests/agent/test_taxonomy.py
uv run ruff check .
git add lewis_api/agent/taxonomy.py tests/agent/test_taxonomy.py
git commit -m "feat: shared taxonomy module — the contract all extractors emit into"
```

---

## Task 2: Schema — companies, jobs, and profile/served extensions

**Files:**
- Modify: `lewis_api/db/models.py`
- Create: `alembic/versions/<generated>_job_corpus.py`
- Test: `tests/test_job_corpus_schema.py`

**Interfaces:**
- Consumes: `TAXONOMY_VERSION` from Task 1.
- Produces: ORM models `Company` and `Job`; `UserProfile.experience`,
  `UserProfile.experience_extracted_at`; `ServedJob.prefs_fingerprint`,
  `ServedJob.match_record`.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_job_corpus_schema.py
import uuid
from datetime import datetime, timezone

from lewis_api.db.models import Company, Job, ServedJob, User, UserProfile


async def test_job_round_trips_with_facets(db_session):
    company = Company(
        name="Acme", source="greenhouse", board_token="acme", industry="devtools"
    )
    db_session.add(company)
    await db_session.flush()

    job = Job(
        company_id=company.id,
        source="greenhouse",
        external_id="1",
        url="https://boards.greenhouse.io/acme/jobs/1",
        title="Senior Backend Engineer",
        location_raw="San Francisco, CA",
        description="Go and Postgres.",
        role_family="backend_engineering",
        seniority="senior",
        work_mode="onsite",
        employment_type="full_time",
        location_city="San Francisco",
        location_country="US",
        skill_tags=["go", "postgres"],
        facets={"comp_min": 180000},
        taxonomy_version=1,
        is_open=True,
        first_seen_at=datetime.now(timezone.utc),
        last_seen_at=datetime.now(timezone.utc),
    )
    db_session.add(job)
    await db_session.commit()

    loaded = await db_session.get(Job, job.id)
    assert loaded.skill_tags == ["go", "postgres"]
    assert loaded.facets["comp_min"] == 180000
    assert loaded.role_family == "backend_engineering"


async def test_profile_and_served_job_carry_the_new_columns(db_session):
    user = User(email="a@b.com", password_hash="x")
    db_session.add(user)
    await db_session.flush()

    db_session.add(
        UserProfile(
            user_id=user.id,
            structured_prefs={},
            experience={"years_total": 6, "skills": ["go"]},
        )
    )
    db_session.add(
        ServedJob(
            user_id=user.id,
            job_key="https://x/1",
            prefs_fingerprint="abc123",
            match_record={"role_family": "matched"},
        )
    )
    await db_session.commit()

    profile = await db_session.get(UserProfile, user.id)
    assert profile.experience["years_total"] == 6
    served = await db_session.get(ServedJob, (user.id, "https://x/1"))
    assert served.prefs_fingerprint == "abc123"
    assert served.match_record["role_family"] == "matched"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_job_corpus_schema.py -v`
Expected: FAIL with `ImportError: cannot import name 'Company'`

- [ ] **Step 3: Add the models**

Append to `lewis_api/db/models.py` (and add `Boolean`, `ARRAY` to the
`sqlalchemy` import line):

```python
class Company(Base):
    __tablename__ = "companies"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    name: Mapped[str] = mapped_column(String, nullable=False)
    source: Mapped[str] = mapped_column(String, nullable=False)
    board_token: Mapped[str] = mapped_column(String, nullable=False)
    industry: Mapped[str] = mapped_column(String, nullable=False, default="unknown")
    size: Mapped[str | None] = mapped_column(String, nullable=True)
    stage: Mapped[str | None] = mapped_column(String, nullable=True)
    last_seen_at: Mapped[_dt | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class Job(Base):
    __tablename__ = "jobs"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    company_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("companies.id"), index=True, nullable=False
    )
    source: Mapped[str] = mapped_column(String, nullable=False)
    external_id: Mapped[str] = mapped_column(String, nullable=False)
    # Normalized URL — the dedup key, matching agent.normalize.job_key().
    url: Mapped[str] = mapped_column(String, unique=True, nullable=False)
    title: Mapped[str] = mapped_column(String, nullable=False)
    location_raw: Mapped[str | None] = mapped_column(String, nullable=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    posted_at: Mapped[str | None] = mapped_column(String, nullable=True)
    compensation_raw: Mapped[str | None] = mapped_column(String, nullable=True)

    role_family: Mapped[str | None] = mapped_column(String, index=True, nullable=True)
    seniority: Mapped[str | None] = mapped_column(String, index=True, nullable=True)
    work_mode: Mapped[str | None] = mapped_column(String, index=True, nullable=True)
    employment_type: Mapped[str | None] = mapped_column(String, nullable=True)
    location_city: Mapped[str | None] = mapped_column(String, index=True, nullable=True)
    location_region: Mapped[str | None] = mapped_column(String, nullable=True)
    location_country: Mapped[str | None] = mapped_column(String, nullable=True)
    skill_tags: Mapped[list[str]] = mapped_column(
        ARRAY(String), nullable=False, default=list
    )
    facets: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)

    taxonomy_version: Mapped[int | None] = mapped_column(
        Integer, index=True, nullable=True
    )
    tagged_at: Mapped[_dt | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    first_seen_at: Mapped[_dt] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    last_seen_at: Mapped[_dt] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    is_open: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
```

Add to `UserProfile`:

```python
    experience: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)
    experience_extracted_at: Mapped[_dt | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
```

Add to `ServedJob`:

```python
    prefs_fingerprint: Mapped[str | None] = mapped_column(
        String, index=True, nullable=True
    )
    match_record: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)
```

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest tests/test_job_corpus_schema.py -v`
Expected: PASS (2 tests). The suite builds its schema with `create_all`, so it
passes before the migration exists.

- [ ] **Step 5: Generate and review the migration**

```bash
docker compose up -d
uv run alembic revision --autogenerate -m "job_corpus"
```

Open the generated file and verify it contains `create_table('companies')`,
`create_table('jobs')`, and `add_column` calls for the four new columns. Add
the GIN index on `skill_tags` by hand at the end of `upgrade()` — autogenerate
does not emit it:

```python
    op.create_index(
        "ix_jobs_skill_tags",
        "jobs",
        ["skill_tags"],
        postgresql_using="gin",
    )
```

and the matching drop as the first line of `downgrade()`:

```python
    op.drop_index("ix_jobs_skill_tags", table_name="jobs")
```

- [ ] **Step 6: Apply and verify the migration**

```bash
uv run alembic upgrade head
uv run alembic downgrade -1
uv run alembic upgrade head
```

Expected: all three succeed with no error. The down/up round trip proves the
downgrade path works.

- [ ] **Step 7: Run the full suite, format, lint, commit**

```bash
uv run pytest -q
uv run black lewis_api/db/models.py tests/test_job_corpus_schema.py
uv run ruff check .
git add lewis_api/db/models.py alembic/versions/ tests/test_job_corpus_schema.py
git commit -m "feat: job corpus schema — companies, jobs, profile and served-job extensions"
```

---

# Phase 2 — Ingestion and tagging

## Task 3: Normalize postings and upsert them

**Files:**
- Create: `lewis_api/jobs_db/__init__.py`, `lewis_api/jobs_db/normalize.py`,
  `lewis_api/jobs_db/repository.py`
- Test: `tests/jobs_db/__init__.py`, `tests/jobs_db/test_repository.py`

**Interfaces:**
- Consumes: `Job`, `Company` (Task 2); `job_key` from
  `lewis_api.agent.normalize`.
- Produces:
  - `normalize.posting_to_row(job: dict, company_id) -> dict`
  - `repository.upsert_company(session, entry) -> uuid.UUID`
  - `repository.upsert_jobs(session, rows) -> int`
  - `repository.close_missing(session, company_ids, seen_urls) -> int`

- [ ] **Step 1: Write the failing test**

```python
# tests/jobs_db/test_repository.py
from lewis_api.agent.sources.seed import SeedEntry
from lewis_api.db.models import Job
from lewis_api.jobs_db import repository
from lewis_api.jobs_db.normalize import posting_to_row
from sqlalchemy import select

ENTRY = SeedEntry(
    company="Acme", source="greenhouse", board_token="acme", industry="devtools"
)


def _posting(external_id: str, url: str) -> dict:
    return {
        "source": "greenhouse",
        "company": "Acme",
        "board_token": "acme",
        "external_id": external_id,
        "title": "Backend Engineer",
        "location": "Remote",
        "url": url,
        "description": "Go.",
    }


async def test_upsert_is_idempotent_and_refreshes_last_seen(db_session):
    company_id = await repository.upsert_company(db_session, ENTRY)
    rows = [posting_to_row(_posting("1", "https://x.com/a/1"), company_id)]

    assert await repository.upsert_jobs(db_session, rows) == 1
    assert await repository.upsert_jobs(db_session, rows) == 1

    jobs = (await db_session.scalars(select(Job))).all()
    assert len(jobs) == 1
    assert jobs[0].last_seen_at >= jobs[0].first_seen_at


async def test_close_missing_only_touches_the_named_companies(db_session):
    acme = await repository.upsert_company(db_session, ENTRY)
    other = await repository.upsert_company(
        db_session,
        SeedEntry(
            company="Other", source="ashby", board_token="other", industry="fintech"
        ),
    )
    await repository.upsert_jobs(
        db_session,
        [
            posting_to_row(_posting("1", "https://x.com/a/1"), acme),
            posting_to_row(_posting("2", "https://x.com/a/2"), acme),
            posting_to_row(_posting("3", "https://x.com/b/3"), other),
        ],
    )

    # Acme's sweep saw only job 1. Other's board failed, so it is not swept.
    closed = await repository.close_missing(
        db_session, [acme], {"https://x.com/a/1"}
    )
    assert closed == 1

    by_url = {j.url: j for j in (await db_session.scalars(select(Job))).all()}
    assert by_url["https://x.com/a/1"].is_open is True
    assert by_url["https://x.com/a/2"].is_open is False
    # Untouched: its company was not in the swept set.
    assert by_url["https://x.com/b/3"].is_open is True
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/jobs_db/test_repository.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'lewis_api.jobs_db'`

- [ ] **Step 3: Write the implementation**

```python
# lewis_api/jobs_db/__init__.py
```

```python
# lewis_api/jobs_db/normalize.py
from lewis_api.agent.normalize import job_key


def posting_to_row(job: dict, company_id) -> dict:
    """Map a board posting (agent.state.Job shape) onto a `jobs` row.

    Facet columns are left unset — tagging is a separate pass.
    """
    return {
        "company_id": company_id,
        "source": job["source"],
        "external_id": job["external_id"],
        "url": job_key(job),
        "title": job.get("title", ""),
        "location_raw": job.get("location"),
        "description": (job.get("description") or "")[:4000],
        "posted_at": job.get("posted_at"),
        "compensation_raw": job.get("compensation"),
    }
```

```python
# lewis_api/jobs_db/repository.py
from datetime import datetime, timezone

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from lewis_api.agent.sources.seed import SeedEntry
from lewis_api.db.models import Company, Job


async def upsert_company(session: AsyncSession, entry: SeedEntry):
    existing = await session.scalar(
        select(Company).where(
            Company.source == entry.source, Company.board_token == entry.board_token
        )
    )
    now = datetime.now(timezone.utc)
    if existing is not None:
        existing.name = entry.company
        existing.industry = entry.industry
        existing.last_seen_at = now
        await session.flush()
        return existing.id
    company = Company(
        name=entry.company,
        source=entry.source,
        board_token=entry.board_token,
        industry=entry.industry,
        last_seen_at=now,
    )
    session.add(company)
    await session.flush()
    return company.id


async def upsert_jobs(session: AsyncSession, rows: list[dict]) -> int:
    """Insert new postings, refresh `last_seen_at` on ones we've seen before.

    Facet columns are deliberately untouched on conflict so a re-fetch never
    discards existing tags.
    """
    if not rows:
        return 0
    now = datetime.now(timezone.utc)
    stmt = insert(Job).values(
        [{**r, "first_seen_at": now, "last_seen_at": now, "is_open": True} for r in rows]
    )
    stmt = stmt.on_conflict_do_update(
        index_elements=[Job.url],
        set_={
            "last_seen_at": now,
            "is_open": True,
            "title": stmt.excluded.title,
            "location_raw": stmt.excluded.location_raw,
            "description": stmt.excluded.description,
        },
    )
    await session.execute(stmt)
    await session.commit()
    return len(rows)


async def close_missing(
    session: AsyncSession, company_ids: list, seen_urls: set[str]
) -> int:
    """Mark jobs closed when their board answered this sweep but didn't list them.

    Scoped to `company_ids` on purpose: a board that failed to respond must not
    have its entire job list closed.
    """
    if not company_ids:
        return 0
    result = await session.execute(
        update(Job)
        .where(
            Job.company_id.in_(company_ids),
            Job.is_open.is_(True),
            Job.url.notin_(seen_urls or {""}),
        )
        .values(is_open=False)
    )
    await session.commit()
    return result.rowcount
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/jobs_db/test_repository.py -v`
Expected: PASS (2 tests)

- [ ] **Step 5: Format, lint, commit**

```bash
uv run black lewis_api/jobs_db tests/jobs_db
uv run ruff check .
git add lewis_api/jobs_db tests/jobs_db
git commit -m "feat: job corpus repository — upsert and board-scoped sweep close"
```

---

## Task 4: LLM tagger

**Files:**
- Create: `lewis_api/ingest/__init__.py`, `lewis_api/ingest/tagger.py`
- Test: `tests/ingest/__init__.py`, `tests/ingest/test_tagger.py`

**Interfaces:**
- Consumes: `job_facet_schema()`, `TAXONOMY_VERSION`, `SKILLS`, `ROLE_FAMILIES`
  (Task 1); `Job` (Task 2).
- Produces:
  - `tagger.build_batch_prompt(jobs: list[Job]) -> tuple[str, str]` → (system, user)
  - `tagger.apply_tags(session, tags: list[dict]) -> int`
  - `tagger.tag_untagged(session, llm, *, batch_size: int = 20, limit: int | None = None) -> int`

- [ ] **Step 1: Write the failing test**

```python
# tests/ingest/test_tagger.py
from datetime import datetime, timezone

from lewis_api.agent.taxonomy import TAXONOMY_VERSION
from lewis_api.db.models import Company, Job
from lewis_api.ingest import tagger
from sqlalchemy import select


class FakeLLM:
    """Returns one facet payload per job in the batch, echoing external_id."""

    def __init__(self):
        self.calls = 0

    async def structured(self, system, user, tool_name, schema):
        self.calls += 1
        import json

        ids = [j["external_id"] for j in json.loads(user.split("Jobs:\n", 1)[1])]
        return {
            "tags": [
                {
                    "external_id": i,
                    "role_family": "backend_engineering",
                    "seniority": "senior",
                    "work_mode": "remote",
                    "employment_type": "full_time",
                    "skill_tags": ["go", "postgres"],
                    "comp_min": 180000,
                }
                for i in ids
            ]
        }


async def _seed_jobs(db_session, n: int):
    company = Company(
        name="Acme", source="greenhouse", board_token="acme", industry="devtools"
    )
    db_session.add(company)
    await db_session.flush()
    now = datetime.now(timezone.utc)
    for i in range(n):
        db_session.add(
            Job(
                company_id=company.id,
                source="greenhouse",
                external_id=str(i),
                url=f"https://x.com/a/{i}",
                title="Backend Engineer",
                description="Go.",
                first_seen_at=now,
                last_seen_at=now,
            )
        )
    await db_session.commit()


async def test_tag_untagged_writes_facets_and_version(db_session):
    await _seed_jobs(db_session, 3)
    tagged = await tagger.tag_untagged(db_session, FakeLLM(), batch_size=20)
    assert tagged == 3

    jobs = (await db_session.scalars(select(Job))).all()
    for job in jobs:
        assert job.role_family == "backend_engineering"
        assert job.skill_tags == ["go", "postgres"]
        assert job.facets["comp_min"] == 180000
        assert job.taxonomy_version == TAXONOMY_VERSION
        assert job.tagged_at is not None


async def test_tag_untagged_batches_by_batch_size(db_session):
    await _seed_jobs(db_session, 5)
    llm = FakeLLM()
    await tagger.tag_untagged(db_session, llm, batch_size=2)
    assert llm.calls == 3  # 2 + 2 + 1


async def test_already_tagged_jobs_are_skipped(db_session):
    await _seed_jobs(db_session, 2)
    await tagger.tag_untagged(db_session, FakeLLM(), batch_size=20)
    llm = FakeLLM()
    assert await tagger.tag_untagged(db_session, llm, batch_size=20) == 0
    assert llm.calls == 0


async def test_out_of_vocabulary_values_are_rejected_not_written(db_session):
    await _seed_jobs(db_session, 1)

    class BadLLM:
        async def structured(self, system, user, tool_name, schema):
            return {
                "tags": [
                    {
                        "external_id": "0",
                        "role_family": "wizardry",  # not in the taxonomy
                        "seniority": "senior",
                        "work_mode": "remote",
                        "employment_type": "full_time",
                        "skill_tags": ["go", "telepathy"],
                    }
                ]
            }

    await tagger.tag_untagged(db_session, BadLLM(), batch_size=20)
    job = (await db_session.scalars(select(Job))).one()
    assert job.role_family == "unknown"
    assert job.skill_tags == ["go"]  # unknown skill dropped
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/ingest/test_tagger.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'lewis_api.ingest'`

- [ ] **Step 3: Write the implementation**

```python
# lewis_api/ingest/__init__.py
```

```python
# lewis_api/ingest/tagger.py
"""Projects raw postings into the shared taxonomy.

Runs at ingest time, never on the request path. Values the LLM invents are
coerced to `unknown` (or dropped, for skills) rather than trusted — the
taxonomy is the contract, and this is where it's enforced.
"""

import json
import logging
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from lewis_api.agent import taxonomy
from lewis_api.db.models import Job

logger = logging.getLogger(__name__)

_SYSTEM = (
    "Tag each job posting with facets drawn ONLY from the allowed values in the "
    "schema. Use 'unknown' when the posting gives no clear signal — never guess. "
    "skill_tags: include only skills the posting explicitly mentions. "
    "Return one entry per job, echoing its external_id."
)

_ENUM_FIELDS = {
    "role_family": taxonomy.ROLE_FAMILIES,
    "seniority": taxonomy.SENIORITY,
    "work_mode": taxonomy.WORK_MODES,
    "employment_type": taxonomy.EMPLOYMENT_TYPES,
}

_SPARSE_FIELDS = (
    "comp_min",
    "comp_max",
    "years_min",
    "years_max",
    "visa_sponsorship",
)


def build_batch_prompt(jobs: list[Job]) -> tuple[str, str]:
    compact = [
        {
            "external_id": j.external_id,
            "title": j.title,
            "location": j.location_raw,
            "description": (j.description or "")[:600],
        }
        for j in jobs
    ]
    return _SYSTEM, "Jobs:\n" + json.dumps(compact)


def _clean(tag: dict) -> dict:
    """Coerce a raw LLM tag into in-vocabulary values."""
    out = {}
    for field, allowed in _ENUM_FIELDS.items():
        value = tag.get(field)
        out[field] = value if value in allowed else "unknown"
    out["skill_tags"] = [s for s in tag.get("skill_tags") or [] if s in taxonomy.SKILLS]
    for field in ("location_city", "location_region", "location_country"):
        out[field] = tag.get(field)
    out["facets"] = {
        f: tag[f] for f in _SPARSE_FIELDS if tag.get(f) is not None
    }
    return out


async def apply_tags(session: AsyncSession, tags: list[dict]) -> int:
    """Write cleaned facets onto jobs, keyed by external_id."""
    by_id = {t["external_id"]: t for t in tags if t.get("external_id")}
    if not by_id:
        return 0
    jobs = (
        await session.scalars(select(Job).where(Job.external_id.in_(by_id)))
    ).all()
    now = datetime.now(timezone.utc)
    count = 0
    for job in jobs:
        cleaned = _clean(by_id[job.external_id])
        for field, value in cleaned.items():
            setattr(job, field, value)
        job.taxonomy_version = taxonomy.TAXONOMY_VERSION
        job.tagged_at = now
        count += 1
    await session.commit()
    return count


async def tag_untagged(
    session: AsyncSession,
    llm,
    *,
    batch_size: int = 20,
    limit: int | None = None,
) -> int:
    """Tag every job whose taxonomy_version is stale. Fail-open per batch."""
    query = select(Job).where(
        (Job.taxonomy_version.is_(None))
        | (Job.taxonomy_version < taxonomy.TAXONOMY_VERSION)
    )
    if limit is not None:
        query = query.limit(limit)
    pending = list(await session.scalars(query))

    schema = {
        "type": "object",
        "properties": {
            "tags": {"type": "array", "items": taxonomy.job_facet_schema()}
        },
        "required": ["tags"],
    }

    tagged = 0
    for start in range(0, len(pending), batch_size):
        batch = pending[start : start + batch_size]
        system, user = build_batch_prompt(batch)
        try:
            result = await llm.structured(
                system=system, user=user, tool_name="tag_jobs", schema=schema
            )
        except Exception:  # noqa: BLE001
            # Fail open: these rows keep a stale version and retry next run.
            logger.warning("tagging batch failed (%d jobs)", len(batch), exc_info=True)
            continue
        tagged += await apply_tags(session, result.get("tags", []))
    return tagged
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/ingest/test_tagger.py -v`
Expected: PASS (4 tests)

- [ ] **Step 5: Format, lint, commit**

```bash
uv run black lewis_api/ingest tests/ingest
uv run ruff check .
git add lewis_api/ingest tests/ingest
git commit -m "feat: job tagger — projects postings into the taxonomy, rejects out-of-vocab values"
```

---

## Task 5: Ingestion pipeline

**Files:**
- Create: `lewis_api/ingest/pipeline.py`
- Test: `tests/ingest/test_pipeline.py`

**Interfaces:**
- Consumes: `repository.upsert_company/upsert_jobs/close_missing` (Task 3),
  `posting_to_row` (Task 3), `tagger.tag_untagged` (Task 4).
- Produces: `pipeline.ingest_boards(session, entries, fetch_one, llm) -> IngestReport`
  where `IngestReport` is a dataclass with `boards_ok`, `boards_failed`,
  `jobs_upserted`, `jobs_closed`, `jobs_tagged`.

`fetch_one` is injected as `async def fetch_one(entry) -> list[dict]` so tests
never touch the network and the cron worker can pass the real fetcher.

- [ ] **Step 1: Write the failing test**

```python
# tests/ingest/test_pipeline.py
from lewis_api.agent.sources.seed import SeedEntry
from lewis_api.db.models import Job
from lewis_api.ingest import pipeline
from sqlalchemy import select


class FakeLLM:
    """Returns one facet payload per job in the batch, echoing external_id.

    Defined locally rather than imported from test_tagger — `tests/` is not an
    importable package, and making it one would change how pytest resolves the
    existing suite.
    """

    def __init__(self):
        self.calls = 0

    async def structured(self, system, user, tool_name, schema):
        self.calls += 1
        import json

        ids = [j["external_id"] for j in json.loads(user.split("Jobs:\n", 1)[1])]
        return {
            "tags": [
                {
                    "external_id": i,
                    "role_family": "backend_engineering",
                    "seniority": "senior",
                    "work_mode": "remote",
                    "employment_type": "full_time",
                    "skill_tags": ["go", "postgres"],
                    "comp_min": 180000,
                }
                for i in ids
            ]
        }


A = SeedEntry(company="A", source="greenhouse", board_token="a", industry="devtools")
B = SeedEntry(company="B", source="ashby", board_token="b", industry="fintech")


def _posting(company, external_id, url):
    return {
        "source": company.source,
        "company": company.company,
        "board_token": company.board_token,
        "external_id": external_id,
        "title": "Backend Engineer",
        "location": "Remote",
        "url": url,
        "description": "Go.",
    }


async def test_ingest_upserts_tags_and_reports(db_session):
    async def fetch_one(entry):
        return [_posting(entry, "1", f"https://x.com/{entry.board_token}/1")]

    report = await pipeline.ingest_boards(
        db_session, [A, B], fetch_one, FakeLLM()
    )
    assert report.boards_ok == 2
    assert report.boards_failed == 0
    assert report.jobs_upserted == 2
    assert report.jobs_tagged == 2

    jobs = (await db_session.scalars(select(Job))).all()
    assert all(j.role_family == "backend_engineering" for j in jobs)


async def test_a_failed_board_does_not_close_its_jobs(db_session):
    async def ok(entry):
        return [_posting(entry, "1", f"https://x.com/{entry.board_token}/1")]

    await pipeline.ingest_boards(db_session, [A, B], ok, FakeLLM())

    async def a_fails(entry):
        if entry.board_token == "a":
            raise RuntimeError("board 500")
        # B answered but no longer lists job 1.
        return []

    report = await pipeline.ingest_boards(db_session, [A, B], a_fails, FakeLLM())
    assert report.boards_failed == 1
    assert report.jobs_closed == 1  # only B's

    by_url = {j.url: j for j in (await db_session.scalars(select(Job))).all()}
    assert by_url["https://x.com/a/1"].is_open is True
    assert by_url["https://x.com/b/1"].is_open is False
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/ingest/test_pipeline.py -v`
Expected: FAIL with `ImportError: cannot import name 'pipeline'`

- [ ] **Step 3: Write the implementation**

```python
# lewis_api/ingest/pipeline.py
"""Fetch → normalize → upsert → tag → sweep-close.

One function, two triggers: the seed script calls it once, the future cron
worker calls it on a timer. Nothing about the call site changes.
"""

import logging
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from lewis_api.agent.sources.seed import SeedEntry
from lewis_api.ingest.tagger import tag_untagged
from lewis_api.jobs_db import repository
from lewis_api.jobs_db.normalize import posting_to_row

logger = logging.getLogger(__name__)


@dataclass
class IngestReport:
    boards_ok: int = 0
    boards_failed: int = 0
    jobs_upserted: int = 0
    jobs_closed: int = 0
    jobs_tagged: int = 0


async def ingest_boards(
    session: AsyncSession,
    entries: list[SeedEntry],
    fetch_one,
    llm,
    *,
    batch_size: int = 20,
) -> IngestReport:
    report = IngestReport()
    swept_company_ids: list = []
    seen_urls: set[str] = set()

    for entry in entries:
        company_id = await repository.upsert_company(session, entry)
        try:
            postings = await fetch_one(entry)
        except Exception:  # noqa: BLE001
            # Board didn't answer — exclude it from the sweep so its jobs
            # aren't mistaken for closed.
            logger.warning("board fetch failed: %s", entry.board_token, exc_info=True)
            report.boards_failed += 1
            continue

        report.boards_ok += 1
        swept_company_ids.append(company_id)
        rows = [posting_to_row(p, company_id) for p in postings]
        seen_urls.update(r["url"] for r in rows)
        report.jobs_upserted += await repository.upsert_jobs(session, rows)

    report.jobs_closed = await repository.close_missing(
        session, swept_company_ids, seen_urls
    )
    report.jobs_tagged = await tag_untagged(session, llm, batch_size=batch_size)
    return report
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/ingest -v`
Expected: PASS (6 tests total across tagger and pipeline)

- [ ] **Step 5: Format, lint, commit**

```bash
uv run black lewis_api/ingest tests/ingest
uv run ruff check .
git add lewis_api/ingest tests/ingest
git commit -m "feat: ingest pipeline — one function for both the seed script and the future cron worker"
```

---

## Task 6: Seed script and the committed fixture corpus

**Files:**
- Create: `scripts/seed_jobs.py`, `scripts/dump_fixtures.py`
- Create: `tests/fixtures/tagged_jobs.json`
- Test: `tests/test_fixture_corpus.py`

**Interfaces:**
- Consumes: `ingest_boards` (Task 5), `AnthropicLLM`, `load_seed`.
- Produces: `tests/fixtures/tagged_jobs.json` — a committed list of tagged job
  dicts. Task 9 and Task 11 load this; it is the golden corpus.

**Cost note:** `seed_jobs.py` is the only script in this plan that makes live
Anthropic calls. Run it **once**, with `--boards 90`. Do not re-run it to
"check that it works" — use `--dry-run` for that.

- [ ] **Step 1: Write the seed script**

```python
# scripts/seed_jobs.py
"""One-off corpus seed. Run once — this spends real API budget.

    uv run python scripts/seed_jobs.py --boards 90
    uv run python scripts/seed_jobs.py --dry-run     # fetch + upsert, no tagging
"""

import argparse
import asyncio
import logging

import httpx

from lewis_api.agent.llm import AnthropicLLM
from lewis_api.agent.sources.ashby import fetch_ashby
from lewis_api.agent.sources.greenhouse import fetch_greenhouse
from lewis_api.agent.sources.seed import load_seed
from lewis_api.db.base import async_session_maker
from lewis_api.ingest.pipeline import ingest_boards

logging.basicConfig(level=logging.INFO)


class _NoopLLM:
    async def structured(self, system, user, tool_name, schema):
        return {"tags": []}


async def main(boards: int, dry_run: bool) -> None:
    entries = load_seed()[:boards]

    async with httpx.AsyncClient(timeout=10) as client:

        async def fetch_one(entry):
            fetcher = (
                fetch_greenhouse if entry.source == "greenhouse" else fetch_ashby
            )
            return await fetcher(entry.board_token, client)

        llm = _NoopLLM() if dry_run else AnthropicLLM()
        async with async_session_maker() as session:
            report = await ingest_boards(session, entries, fetch_one, llm)

    print(report)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--boards", type=int, default=90)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    asyncio.run(main(args.boards, args.dry_run))
```

- [ ] **Step 2: Dry-run to verify fetch and upsert work**

```bash
docker compose up -d
uv run alembic upgrade head
uv run python scripts/seed_jobs.py --boards 5 --dry-run
```

Expected: an `IngestReport` with `boards_ok=5`, `jobs_upserted > 0`,
`jobs_tagged=0`.

- [ ] **Step 3: Run the real seed — once**

```bash
uv run python scripts/seed_jobs.py --boards 90
```

Expected: `boards_ok` near 90, `jobs_tagged` equal to `jobs_upserted`. Record
the reported counts in the commit message so the cost estimate can be checked
against reality.

- [ ] **Step 4: Write the fixture dumper**

```python
# scripts/dump_fixtures.py
"""Freeze a slice of the real tagged corpus as the golden-test fixture.

Fixtures must come from the real tagger, not from imagination — hand-authored
tags drift from what the tagger actually emits.

    uv run python scripts/dump_fixtures.py
"""

import asyncio
import json
from pathlib import Path

from sqlalchemy import select

from lewis_api.db.base import async_session_maker
from lewis_api.db.models import Company, Job

OUT = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "tagged_jobs.json"

FIELDS = (
    "external_id", "url", "title", "role_family", "seniority", "work_mode",
    "employment_type", "location_city", "location_region", "location_country",
    "skill_tags", "facets", "taxonomy_version",
)


async def main() -> None:
    async with async_session_maker() as session:
        rows = (
            await session.execute(
                select(Job, Company.name, Company.industry)
                .join(Company, Job.company_id == Company.id)
                .where(Job.taxonomy_version.isnot(None))
                .order_by(Job.url)
                .limit(60)
            )
        ).all()

    payload = [
        {**{f: getattr(job, f) for f in FIELDS}, "company": name, "industry": industry}
        for job, name, industry in rows
    ]
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n")
    print(f"wrote {len(payload)} jobs to {OUT}")


if __name__ == "__main__":
    asyncio.run(main())
```

- [ ] **Step 5: Generate the fixture**

```bash
uv run python scripts/dump_fixtures.py
```

Expected: `wrote 60 jobs to .../tests/fixtures/tagged_jobs.json`

- [ ] **Step 6: Expose the corpus as a pytest fixture**

Append to `tests/conftest.py`. It goes here rather than in a test module
because Task 11 needs it too, and `tests/` is not an importable package —
a pytest fixture is the idiomatic way to share it.

```python
import json
from pathlib import Path

_FIXTURE_JOBS = Path(__file__).parent / "fixtures" / "tagged_jobs.json"


@pytest.fixture
def fixture_jobs() -> list[dict]:
    """The committed golden corpus, generated by the real tagger."""
    return json.loads(_FIXTURE_JOBS.read_text())
```

- [ ] **Step 7: Write the fixture-validity test**

```python
# tests/test_fixture_corpus.py
from lewis_api.agent import taxonomy


def test_fixture_corpus_is_non_trivial(fixture_jobs):
    assert len(fixture_jobs) >= 20
    assert len({j["role_family"] for j in fixture_jobs}) >= 3


def test_every_fixture_tag_is_in_the_taxonomy(fixture_jobs):
    for job in fixture_jobs:
        assert job["role_family"] in taxonomy.ROLE_FAMILIES, job["url"]
        assert job["seniority"] in taxonomy.SENIORITY, job["url"]
        assert job["work_mode"] in taxonomy.WORK_MODES, job["url"]
        assert job["employment_type"] in taxonomy.EMPLOYMENT_TYPES, job["url"]
        for skill in job["skill_tags"]:
            assert skill in taxonomy.SKILLS, f"{job['url']}: {skill}"


def test_fixture_corpus_matches_the_current_taxonomy_version(fixture_jobs):
    for job in fixture_jobs:
        assert job["taxonomy_version"] == taxonomy.TAXONOMY_VERSION
```

- [ ] **Step 8: Run tests, format, lint, commit**

```bash
uv run pytest tests/test_fixture_corpus.py -v
uv run black scripts tests/test_fixture_corpus.py tests/conftest.py
uv run ruff check .
git add scripts tests/fixtures tests/test_fixture_corpus.py tests/conftest.py
git commit -m "feat: corpus seed script and committed golden fixture corpus"
```

---

# Phase 3 — Matching

## Task 7: Preference model and fingerprint

**Files:**
- Create: `lewis_api/agent/prefs_model.py`
- Test: `tests/agent/test_prefs_model.py`

**Interfaces:**
- Consumes: nothing.
- Produces:
  - `Strength = Literal["hard", "soft", "unstated"]`
  - `PREF_FIELDS: tuple[str, ...]`
  - `get(prefs, field) -> tuple[list, str]` → (values, strength)
  - `merge(prior, stated, retracted) -> dict`
  - `fingerprint(prefs) -> str`
  - `completeness(prefs) -> float`

- [ ] **Step 1: Write the failing test**

```python
# tests/agent/test_prefs_model.py
from lewis_api.agent import prefs_model as pm


def test_get_returns_values_and_strength_with_unstated_default():
    prefs = {"role_family": {"values": ["ml_engineering"], "strength": "hard"}}
    assert pm.get(prefs, "role_family") == (["ml_engineering"], "hard")
    assert pm.get(prefs, "locations") == ([], "unstated")


def test_merge_adds_new_fields():
    merged = pm.merge({}, {"locations": {"values": ["NYC"], "strength": "soft"}}, [])
    assert pm.get(merged, "locations") == (["NYC"], "soft")


def test_merge_replaces_rather_than_accumulating():
    prior = {"locations": {"values": ["NYC"], "strength": "soft"}}
    merged = pm.merge(prior, {"locations": {"values": ["SF"], "strength": "soft"}}, [])
    assert pm.get(merged, "locations")[0] == ["SF"]


def test_merge_retracts_a_field_entirely():
    prior = {"locations": {"values": ["NYC"], "strength": "hard"}}
    merged = pm.merge(prior, {}, ["locations"])
    assert pm.get(merged, "locations") == ([], "unstated")


def test_fingerprint_ignores_soft_and_unstated_changes():
    hard = {"role_family": {"values": ["ml_engineering"], "strength": "hard"}}
    a = {**hard, "locations": {"values": ["NYC"], "strength": "soft"}}
    b = {**hard, "locations": {"values": ["SF"], "strength": "soft"}}
    assert pm.fingerprint(a) == pm.fingerprint(b)


def test_fingerprint_changes_when_a_hard_preference_changes():
    a = {"locations": {"values": ["NYC"], "strength": "hard"}}
    b = {"locations": {"values": ["SF"], "strength": "hard"}}
    assert pm.fingerprint(a) != pm.fingerprint(b)


def test_fingerprint_is_order_insensitive_within_a_field():
    a = {"locations": {"values": ["NYC", "SF"], "strength": "hard"}}
    b = {"locations": {"values": ["SF", "NYC"], "strength": "hard"}}
    assert pm.fingerprint(a) == pm.fingerprint(b)


def test_completeness_rises_as_gating_fields_are_filled():
    empty = pm.completeness({})
    role_only = pm.completeness(
        {"role_family": {"values": ["ml_engineering"], "strength": "hard"}}
    )
    role_and_place = pm.completeness(
        {
            "role_family": {"values": ["ml_engineering"], "strength": "hard"},
            "locations": {"values": ["SF"], "strength": "soft"},
        }
    )
    assert empty < role_only < role_and_place
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/agent/test_prefs_model.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'lewis_api.agent.prefs_model'`

- [ ] **Step 3: Write the implementation**

```python
# lewis_api/agent/prefs_model.py
"""Preferences carry their own strength, per field.

`unstated` is a real third state: "the user didn't mention compensation" has
to be distinguishable from "the user doesn't care about compensation".
"""

import hashlib
import json
from typing import Literal

Strength = Literal["hard", "soft", "unstated"]

# Weight per field for the completeness score that gates clarify-vs-search.
# Role and place are what make a search meaningful at all; the rest refine it.
_WEIGHTS = {
    "role_family": 0.4,
    "locations": 0.25,
    "work_mode": 0.15,
    "seniority": 0.1,
    "skill_tags": 0.05,
    "industry": 0.05,
}

PREF_FIELDS = tuple(_WEIGHTS)


def get(prefs: dict, field: str) -> tuple[list, str]:
    entry = prefs.get(field) or {}
    values = entry.get("values") or []
    strength = entry.get("strength", "unstated")
    if not values:
        return [], "unstated"
    return values, strength


def merge(prior: dict, stated: dict, retracted: list[str]) -> dict:
    """Apply this turn's extraction. Stated fields replace; retracted fields clear."""
    merged = dict(prior)
    for field, entry in (stated or {}).items():
        if not (entry or {}).get("values"):
            continue
        merged[field] = {
            "values": entry["values"],
            "strength": entry.get("strength", "soft"),
        }
    for field in retracted or []:
        merged.pop(field, None)
    return merged


def fingerprint(prefs: dict) -> str:
    """Stable hash of the HARD preferences only.

    Served jobs stay excluded while this is unchanged; a hard-preference change
    makes previously-served jobs eligible again. Soft preferences don't
    exclude anything, so they must not affect the fingerprint.
    """
    hard = {
        field: sorted(get(prefs, field)[0])
        for field in sorted(prefs)
        if get(prefs, field)[1] == "hard"
    }
    blob = json.dumps(hard, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode()).hexdigest()[:32]


def completeness(prefs: dict) -> float:
    """0.0–1.0. Deterministic and tunable without touching a prompt."""
    return sum(
        weight for field, weight in _WEIGHTS.items() if get(prefs, field)[0]
    )
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/agent/test_prefs_model.py -v`
Expected: PASS (8 tests)

- [ ] **Step 5: Format, lint, commit**

```bash
uv run black lewis_api/agent/prefs_model.py tests/agent/test_prefs_model.py
uv run ruff check .
git add lewis_api/agent/prefs_model.py tests/agent/test_prefs_model.py
git commit -m "feat: strength-carrying preference model with hard-pref fingerprint"
```

---

## Task 8: Resume experience extractor

**Files:**
- Create: `lewis_api/agent/experience.py`
- Test: `tests/agent/test_experience.py`

**Interfaces:**
- Consumes: taxonomy vocabularies (Task 1).
- Produces:
  - `extract_experience(resume_text: str, llm) -> dict` with keys
    `years_total: int | None`, `skills: list[str]`,
    `role_families: list[str]`, `seniority: str`
  - `suggest_prefs(experience: dict) -> dict` — preference *proposals* in the
    Task 7 shape, all with `strength: "soft"`.

**Invariant to preserve:** experience only ever scores; it never excludes.
`suggest_prefs` returns proposals for `clarify` to confirm — callers must never
merge them directly into `structured_prefs`.

- [ ] **Step 1: Write the failing test**

```python
# tests/agent/test_experience.py
from lewis_api.agent.experience import extract_experience, suggest_prefs


class FakeLLM:
    def __init__(self, payload):
        self.payload = payload

    async def structured(self, system, user, tool_name, schema):
        return self.payload


async def test_extract_keeps_only_in_vocabulary_values():
    llm = FakeLLM(
        {
            "years_total": 6,
            "skills": ["go", "postgres", "telepathy"],
            "role_families": ["backend_engineering", "wizardry"],
            "seniority": "senior",
        }
    )
    out = await extract_experience("resume text", llm)
    assert out["years_total"] == 6
    assert out["skills"] == ["go", "postgres"]
    assert out["role_families"] == ["backend_engineering"]
    assert out["seniority"] == "senior"


async def test_extract_falls_back_to_unknown_seniority():
    llm = FakeLLM({"years_total": None, "skills": [], "seniority": "wizard"})
    out = await extract_experience("resume", llm)
    assert out["seniority"] == "unknown"
    assert out["role_families"] == []


async def test_suggest_prefs_are_soft_proposals_only():
    experience = {
        "years_total": 6,
        "skills": ["go"],
        "role_families": ["backend_engineering"],
        "seniority": "senior",
    }
    proposals = suggest_prefs(experience)
    assert proposals["role_family"]["values"] == ["backend_engineering"]
    assert all(p["strength"] == "soft" for p in proposals.values())


def test_suggest_prefs_is_empty_when_experience_is_empty():
    assert suggest_prefs({}) == {}
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/agent/test_experience.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'lewis_api.agent.experience'`

- [ ] **Step 3: Write the implementation**

```python
# lewis_api/agent/experience.py
"""Projects the resume into the shared taxonomy — once, at upload.

The resume is EVIDENCE, not preference. It participates in scoring and it may
*propose* preferences through clarify, but it never filters and it is never
merged into structured_prefs without the user confirming.
"""

from lewis_api.agent import taxonomy

_SYSTEM = (
    "Extract structured experience from this resume using ONLY the allowed "
    "values in the schema. years_total: total years of professional experience. "
    "role_families: the families the person has actually worked in. seniority: "
    "their current level. Use 'unknown' rather than guessing."
)


def _schema() -> dict:
    return {
        "type": "object",
        "properties": {
            "years_total": {"type": ["integer", "null"]},
            "skills": {
                "type": "array",
                "items": {"type": "string", "enum": sorted(taxonomy.SKILLS)},
            },
            "role_families": {
                "type": "array",
                "items": {"type": "string", "enum": sorted(taxonomy.ROLE_FAMILIES)},
            },
            "seniority": {"type": "string", "enum": sorted(taxonomy.SENIORITY)},
        },
        "required": ["skills", "role_families", "seniority"],
    }


async def extract_experience(resume_text: str, llm) -> dict:
    raw = await llm.structured(
        system=_SYSTEM,
        user=f"Resume:\n{resume_text[:6000]}",
        tool_name="extract_experience",
        schema=_schema(),
    )
    seniority = raw.get("seniority")
    return {
        "years_total": raw.get("years_total"),
        "skills": [s for s in raw.get("skills") or [] if s in taxonomy.SKILLS],
        "role_families": [
            r for r in raw.get("role_families") or [] if r in taxonomy.ROLE_FAMILIES
        ],
        "seniority": seniority if seniority in taxonomy.SENIORITY else "unknown",
    }


def suggest_prefs(experience: dict) -> dict:
    """Preference PROPOSALS derived from the resume, for clarify to confirm.

    Never merge these directly — a career changer's resume would otherwise
    fight the direction they actually want.
    """
    proposals: dict = {}
    families = experience.get("role_families") or []
    if families:
        proposals["role_family"] = {"values": families[:2], "strength": "soft"}
    skills = experience.get("skills") or []
    if skills:
        proposals["skill_tags"] = {"values": skills[:5], "strength": "soft"}
    seniority = experience.get("seniority")
    if seniority and seniority != "unknown":
        proposals["seniority"] = {"values": [seniority], "strength": "soft"}
    return proposals
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/agent/test_experience.py -v`
Expected: PASS (4 tests)

- [ ] **Step 5: Format, lint, commit**

```bash
uv run black lewis_api/agent/experience.py tests/agent/test_experience.py
uv run ruff check .
git add lewis_api/agent/experience.py tests/agent/test_experience.py
git commit -m "feat: resume experience extractor — evidence only, proposes preferences"
```

---

## Task 9: Scorer and match records

**Files:**
- Create: `lewis_api/agent/matcher/__init__.py`, `lewis_api/agent/matcher/score.py`
- Test: `tests/agent/matcher/__init__.py`, `tests/agent/matcher/test_score.py`

**Interfaces:**
- Consumes: `prefs_model.get` (Task 7).
- Produces:
  - `score_job(job: dict, prefs: dict, experience: dict) -> tuple[float, dict]`
    returning `(score, match_record)`. `match_record` maps facet name →
    `{"verdict": "matched" | "mismatched" | "unknown", "contribution": float}`.
  - `passes_hard(job: dict, prefs: dict) -> bool`
  - `FACET_WEIGHTS: dict[str, float]`

`job` here is a plain dict (the fixture shape from Task 6), not an ORM object,
so the scorer stays pure and trivially testable.

**The unknown rule (from the spec) — implement exactly this table:**

| Job facet value | Hard preference | Soft preference |
|---|---|---|
| known, matches | pass, score up | pass, score up |
| known, mismatches | **exclude** | pass, score down |
| unknown | pass, demote, label | pass, demote |

- [ ] **Step 1: Write the failing test**

```python
# tests/agent/matcher/test_score.py
from lewis_api.agent.matcher.score import passes_hard, score_job

JOB = {
    "role_family": "ml_engineering",
    "seniority": "senior",
    "work_mode": "remote",
    "location_city": "San Francisco",
    "skill_tags": ["python", "pytorch"],
    "industry": "ai_ml",
    "facets": {},
}


def _pref(field, values, strength):
    return {field: {"values": values, "strength": strength}}


def test_hard_match_passes_and_scores_up():
    prefs = _pref("role_family", ["ml_engineering"], "hard")
    assert passes_hard(JOB, prefs) is True
    score, record = score_job(JOB, prefs, {})
    assert record["role_family"]["verdict"] == "matched"
    assert score > 0


def test_hard_mismatch_excludes():
    prefs = _pref("role_family", ["sales"], "hard")
    assert passes_hard(JOB, prefs) is False


def test_soft_mismatch_does_not_exclude_but_scores_down():
    prefs = _pref("role_family", ["sales"], "soft")
    assert passes_hard(JOB, prefs) is True
    matched, _ = score_job(JOB, _pref("role_family", ["ml_engineering"], "soft"), {})
    mismatched, record = score_job(JOB, prefs, {})
    assert mismatched < matched
    assert record["role_family"]["verdict"] == "mismatched"


def test_unknown_job_facet_never_excludes_even_for_a_hard_pref():
    job = {**JOB, "work_mode": "unknown"}
    prefs = _pref("work_mode", ["remote"], "hard")
    assert passes_hard(job, prefs) is True
    _, record = score_job(job, prefs, {})
    assert record["work_mode"]["verdict"] == "unknown"


def test_unknown_demotes_below_a_known_match():
    prefs = _pref("work_mode", ["remote"], "soft")
    known, _ = score_job(JOB, prefs, {})
    unknown, _ = score_job({**JOB, "work_mode": "unknown"}, prefs, {})
    assert unknown < known


def test_experience_overlap_raises_score_but_never_excludes():
    prefs = _pref("role_family", ["ml_engineering"], "hard")
    without, _ = score_job(JOB, prefs, {})
    with_exp, record = score_job(JOB, prefs, {"skills": ["python", "pytorch"]})
    assert with_exp > without
    assert record["experience_skills"]["verdict"] == "matched"

    mismatched_exp, _ = score_job(JOB, prefs, {"skills": ["sales"]})
    assert passes_hard(JOB, prefs) is True  # experience never excludes
    assert mismatched_exp <= with_exp


def test_unstated_preferences_contribute_nothing():
    _, record = score_job(JOB, {}, {})
    assert all(v["contribution"] == 0 for v in record.values())
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/agent/matcher/test_score.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'lewis_api.agent.matcher'`

- [ ] **Step 3: Write the implementation**

```python
# lewis_api/agent/matcher/__init__.py
```

```python
# lewis_api/agent/matcher/score.py
"""Deterministic scoring over facet overlap.

Two rules carry the whole design:

  1. Unknown job facets NEVER exclude — they demote and get labeled. "Absent"
     is not "negative"; a hard filter on a rarely-stated facet would drop most
     of the corpus for jobs that may well qualify but didn't say so.
  2. Experience only ever scores. Preferences are the sole source of exclusion,
     so a two-YOE user asking for senior roles gets senior roles.
"""

from lewis_api.agent import prefs_model

# Starting weights. The golden-file tests pin the resulting behavior, so these
# are tunable later against a failing-test signal rather than guesswork.
FACET_WEIGHTS = {
    "role_family": 5.0,
    "locations": 2.5,
    "work_mode": 2.0,
    "seniority": 1.5,
    "skill_tags": 2.0,
    "industry": 1.0,
}

EXPERIENCE_SKILL_WEIGHT = 1.5
UNKNOWN_PENALTY = 0.5

# Preference field -> the job key it is compared against. Every key here must
# also be in prefs_model.PREF_FIELDS, or the classifier can never populate it.
# The sparse `facets` jsonb (comp, years, visa) is stored but not yet matched —
# adding one means adding it in both places.
_JOB_KEY = {
    "role_family": "role_family",
    "locations": "location_city",
    "work_mode": "work_mode",
    "seniority": "seniority",
    "skill_tags": "skill_tags",
    "industry": "industry",
}


def _job_value(job: dict, field: str):
    return job.get(_JOB_KEY[field])


def _verdict(job_value, wanted: list) -> str:
    if job_value in (None, "", "unknown", []):
        return "unknown"
    if isinstance(job_value, list):
        return "matched" if set(job_value) & set(wanted) else "mismatched"
    lowered = {str(w).lower() for w in wanted}
    return "matched" if str(job_value).lower() in lowered else "mismatched"


def passes_hard(job: dict, prefs: dict) -> bool:
    """Exclude only on a KNOWN mismatch against a HARD preference."""
    for field in _JOB_KEY:
        wanted, strength = prefs_model.get(prefs, field)
        if not wanted or strength != "hard":
            continue
        if _verdict(_job_value(job, field), wanted) == "mismatched":
            return False
    return True


def score_job(job: dict, prefs: dict, experience: dict) -> tuple[float, dict]:
    total = 0.0
    record: dict = {}

    for field, weight in FACET_WEIGHTS.items():
        wanted, strength = prefs_model.get(prefs, field)
        if not wanted:
            record[field] = {"verdict": "unstated", "contribution": 0.0}
            continue
        verdict = _verdict(_job_value(job, field), wanted)
        if verdict == "matched":
            contribution = weight
        elif verdict == "unknown":
            contribution = -UNKNOWN_PENALTY
        else:
            contribution = -weight / 2
        total += contribution
        record[field] = {"verdict": verdict, "contribution": round(contribution, 3)}

    resume_skills = set(experience.get("skills") or [])
    overlap = resume_skills & set(job.get("skill_tags") or [])
    contribution = EXPERIENCE_SKILL_WEIGHT * len(overlap)
    total += contribution
    record["experience_skills"] = {
        "verdict": "matched" if overlap else "unstated" if not resume_skills else "mismatched",
        "contribution": round(contribution, 3),
        "overlap": sorted(overlap),
    }

    return round(total, 3), record
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/agent/matcher/test_score.py -v`
Expected: PASS (7 tests)

- [ ] **Step 5: Format, lint, commit**

```bash
uv run black lewis_api/agent/matcher tests/agent/matcher
uv run ruff check .
git add lewis_api/agent/matcher tests/agent/matcher
git commit -m "feat: deterministic scorer with match records; unknowns demote, never exclude"
```

---

## Task 10: Candidate query

**Files:**
- Modify: `lewis_api/jobs_db/repository.py`
- Test: `tests/jobs_db/test_candidate_query.py`

**Interfaces:**
- Consumes: `prefs_model.get` (Task 7), `Job`/`Company` (Task 2).
- Produces: `repository.fetch_candidates(session, prefs, *, exclude_urls, limit=500) -> list[dict]`
  returning job dicts in the same shape as the Task 6 fixtures (so the scorer
  is agnostic to where a job came from).

Only `role_family` and `location_city` are pushed into SQL — they are indexed
and highly selective. Every other hard preference is enforced by
`passes_hard()` in Python, which keeps the unknown-never-excludes rule in one
place instead of duplicating it in SQL.

- [ ] **Step 1: Write the failing test**

```python
# tests/jobs_db/test_candidate_query.py
from datetime import datetime, timezone

from lewis_api.db.models import Company, Job
from lewis_api.jobs_db import repository


async def _seed(db_session):
    company = Company(
        name="Acme", source="greenhouse", board_token="acme", industry="ai_ml"
    )
    db_session.add(company)
    await db_session.flush()
    now = datetime.now(timezone.utc)
    specs = [
        ("1", "ml_engineering", "San Francisco", True, 1),
        ("2", "sales", "San Francisco", True, 1),
        ("3", "ml_engineering", "New York", True, 1),
        ("4", "ml_engineering", "San Francisco", False, 1),  # closed
        ("5", "ml_engineering", "San Francisco", True, None),  # untagged
    ]
    for ext, family, city, is_open, version in specs:
        db_session.add(
            Job(
                company_id=company.id,
                source="greenhouse",
                external_id=ext,
                url=f"https://x.com/a/{ext}",
                title="Engineer",
                role_family=family if version else None,
                seniority="senior",
                work_mode="remote",
                employment_type="full_time",
                location_city=city,
                skill_tags=["python"],
                facets={},
                taxonomy_version=version,
                is_open=is_open,
                first_seen_at=now,
                last_seen_at=now,
            )
        )
    await db_session.commit()


async def test_filters_on_role_family_and_excludes_closed_and_untagged(db_session):
    await _seed(db_session)
    prefs = {"role_family": {"values": ["ml_engineering"], "strength": "hard"}}
    rows = await repository.fetch_candidates(db_session, prefs, exclude_urls=set())
    ids = {r["external_id"] for r in rows}
    assert ids == {"1", "3"}  # not 2 (family), not 4 (closed), not 5 (untagged)


async def test_excluded_urls_are_dropped(db_session):
    await _seed(db_session)
    prefs = {"role_family": {"values": ["ml_engineering"], "strength": "hard"}}
    rows = await repository.fetch_candidates(
        db_session, prefs, exclude_urls={"https://x.com/a/1"}
    )
    assert {r["external_id"] for r in rows} == {"3"}


async def test_soft_role_preference_does_not_filter_in_sql(db_session):
    await _seed(db_session)
    prefs = {"role_family": {"values": ["ml_engineering"], "strength": "soft"}}
    rows = await repository.fetch_candidates(db_session, prefs, exclude_urls=set())
    assert {r["external_id"] for r in rows} == {"1", "2", "3"}


async def test_rows_carry_company_and_industry_for_the_scorer(db_session):
    await _seed(db_session)
    rows = await repository.fetch_candidates(db_session, {}, exclude_urls=set())
    assert rows[0]["company"] == "Acme"
    assert rows[0]["industry"] == "ai_ml"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/jobs_db/test_candidate_query.py -v`
Expected: FAIL with `AttributeError: module ... has no attribute 'fetch_candidates'`

- [ ] **Step 3: Add the query**

Append to `lewis_api/jobs_db/repository.py` (add `from lewis_api.agent import
prefs_model` and `from lewis_api.agent import taxonomy` to the imports):

```python
_ROW_FIELDS = (
    "external_id", "url", "title", "role_family", "seniority", "work_mode",
    "employment_type", "location_city", "location_region", "location_country",
    "skill_tags", "facets",
)


async def fetch_candidates(
    session: AsyncSession,
    prefs: dict,
    *,
    exclude_urls: set[str],
    limit: int = 500,
) -> list[dict]:
    """Open, tagged jobs narrowed by the cheap indexed hard filters.

    Only role_family and location_city are pushed into SQL. Everything else is
    enforced by matcher.score.passes_hard(), so the unknown-never-excludes rule
    lives in exactly one place.
    """
    query = (
        select(Job, Company.name, Company.industry)
        .join(Company, Job.company_id == Company.id)
        .where(
            Job.is_open.is_(True),
            Job.taxonomy_version == taxonomy.TAXONOMY_VERSION,
        )
    )

    families, strength = prefs_model.get(prefs, "role_family")
    if families and strength == "hard":
        query = query.where(Job.role_family.in_(families))

    cities, strength = prefs_model.get(prefs, "locations")
    if cities and strength == "hard":
        query = query.where(Job.location_city.in_(cities))

    if exclude_urls:
        query = query.where(Job.url.notin_(exclude_urls))

    rows = (await session.execute(query.limit(limit))).all()
    return [
        {
            **{f: getattr(job, f) for f in _ROW_FIELDS},
            "company": name,
            "industry": industry,
        }
        for job, name, industry in rows
    ]
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/jobs_db/ -v`
Expected: PASS (6 tests total)

- [ ] **Step 5: Format, lint, commit**

```bash
uv run black lewis_api/jobs_db tests/jobs_db
uv run ruff check .
git add lewis_api/jobs_db tests/jobs_db
git commit -m "feat: candidate query — indexed hard filters in SQL, unknown rule stays in Python"
```

---

## Task 11: The `match()` entry point and golden-file tests

**Files:**
- Create: `lewis_api/agent/matcher/run.py`
- Test: `tests/agent/matcher/test_run.py`, `tests/agent/matcher/test_golden.py`

**Interfaces:**
- Consumes: `passes_hard`/`score_job` (Task 9), `select_results` and
  `filter_by_seniority` (existing), the `fixture_jobs` pytest fixture (Task 6).
- Produces:
  - `match(candidates: list[dict], prefs: dict, experience: dict, *, max_results: int) -> list[dict]`
    where each result is the job dict plus `score`, `match_record`, and
    `reason_facets` (the facet names that scored positively).

`match()` takes candidates as an argument rather than a session, so the golden
tests run against the committed fixture corpus with no database.

- [ ] **Step 1: Write the failing tests**

```python
# tests/agent/matcher/test_run.py
from lewis_api.agent.matcher.run import match

JOBS = [
    {
        "external_id": "1", "url": "u1", "title": "ML Engineer", "company": "A",
        "role_family": "ml_engineering", "seniority": "senior",
        "work_mode": "remote", "location_city": "San Francisco",
        "skill_tags": ["python", "pytorch"], "industry": "ai_ml", "facets": {},
    },
    {
        "external_id": "2", "url": "u2", "title": "Sales Rep", "company": "B",
        "role_family": "sales", "seniority": "senior",
        "work_mode": "remote", "location_city": "San Francisco",
        "skill_tags": [], "industry": "fintech", "facets": {},
    },
]


def test_hard_mismatch_is_excluded_from_results():
    prefs = {"role_family": {"values": ["ml_engineering"], "strength": "hard"}}
    out = match(JOBS, prefs, {}, max_results=7)
    assert [j["external_id"] for j in out] == ["1"]


def test_results_are_sorted_by_score_descending():
    prefs = {"role_family": {"values": ["ml_engineering"], "strength": "soft"}}
    out = match(JOBS, prefs, {}, max_results=7)
    assert [j["external_id"] for j in out] == ["1", "2"]
    assert out[0]["score"] >= out[1]["score"]


def test_every_result_carries_a_match_record_and_reason_facets():
    prefs = {"role_family": {"values": ["ml_engineering"], "strength": "soft"}}
    out = match(JOBS, prefs, {}, max_results=7)
    assert out[0]["match_record"]["role_family"]["verdict"] == "matched"
    assert "role_family" in out[0]["reason_facets"]


def test_max_results_is_honored():
    prefs = {"role_family": {"values": ["ml_engineering"], "strength": "soft"}}
    assert len(match(JOBS, prefs, {}, max_results=1)) == 1


def test_company_diversity_cap_still_applies():
    jobs = [
        {**JOBS[0], "external_id": str(i), "url": f"u{i}", "company": "A"}
        for i in range(5)
    ]
    prefs = {"role_family": {"values": ["ml_engineering"], "strength": "soft"}}
    out = match(jobs, prefs, {}, max_results=7)
    assert len(out) == 2  # COMPANY_CAP
```

```python
# tests/agent/matcher/test_golden.py
"""Golden-file tests over the committed corpus.

Fixed inputs, exact expected ordered job URLs. This is what deterministic
matching buys that LLM ranking could not.
"""

import pytest

from lewis_api.agent.matcher.run import match

CASES = [
    (
        "senior_backend_remote",
        {
            "role_family": {"values": ["backend_engineering"], "strength": "hard"},
            "work_mode": {"values": ["remote"], "strength": "soft"},
        },
        {"skills": ["go", "postgres"], "seniority": "senior"},
    ),
    (
        "ml_no_experience",
        {"role_family": {"values": ["ml_engineering"], "strength": "soft"}},
        {},
    ),
]


# Pinned orderings. Empty on first run — see test_golden_ordering_is_pinned.
EXPECTED: dict[str, list[str]] = {}


@pytest.mark.parametrize("name,prefs,experience", CASES, ids=lambda v: v)
def test_match_is_deterministic(name, prefs, experience, fixture_jobs):
    first = [j["url"] for j in match(fixture_jobs, prefs, experience, max_results=7)]
    second = [j["url"] for j in match(fixture_jobs, prefs, experience, max_results=7)]
    assert first == second


@pytest.mark.parametrize("name,prefs,experience", CASES, ids=lambda v: v)
def test_hard_preferences_are_never_violated(name, prefs, experience, fixture_jobs):
    from lewis_api.agent import prefs_model

    results = match(fixture_jobs, prefs, experience, max_results=7)
    wanted, strength = prefs_model.get(prefs, "role_family")
    if strength == "hard":
        assert all(j["role_family"] in wanted for j in results)


def test_golden_ordering_is_pinned(fixture_jobs):
    """Pin the exact ordering so a scoring change surfaces as a failing test.

    On first run this fails and prints the actual ordering — paste it into
    EXPECTED above and commit. That is the intended workflow.
    """
    actual = {
        name: [j["url"] for j in match(fixture_jobs, p, e, max_results=7)]
        for name, p, e in CASES
    }
    if not EXPECTED:
        pytest.fail(f"EXPECTED is empty. Paste this in and re-run:\n{actual!r}")
    assert actual == EXPECTED
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest tests/agent/matcher/test_run.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'lewis_api.agent.matcher.run'`

- [ ] **Step 3: Write the implementation**

```python
# lewis_api/agent/matcher/run.py
"""Filter → score → cap. The whole matcher, in one readable pass."""

from lewis_api.agent.matcher.score import passes_hard, score_job
from lewis_api.agent.select_results import select_results
from lewis_api.agent.seniority import filter_by_seniority


def _flatten_prefs_for_caps(prefs: dict) -> dict:
    """select_results/seniority still read the flat legacy shape."""
    from lewis_api.agent import prefs_model

    values, _ = prefs_model.get(prefs, "seniority")
    return {"seniority": values[0] if values else None}


def match(
    candidates: list[dict],
    prefs: dict,
    experience: dict,
    *,
    max_results: int,
) -> list[dict]:
    scored = []
    for job in candidates:
        if not passes_hard(job, prefs):
            continue
        score, record = score_job(job, prefs, experience)
        scored.append(
            {
                **job,
                "score": score,
                "match_record": record,
                "reason_facets": [
                    f for f, v in record.items() if v["contribution"] > 0
                ],
            }
        )

    scored.sort(key=lambda j: (-j["score"], j["url"]))
    legacy_prefs = _flatten_prefs_for_caps(prefs)
    eligible = filter_by_seniority(scored, legacy_prefs)
    return select_results(eligible, legacy_prefs, max_results)
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/agent/matcher/test_run.py -v`
Expected: PASS (5 tests)

- [ ] **Step 5: Pin the golden ordering**

```bash
uv run pytest tests/agent/matcher/test_golden.py -v
```

Expected: `test_golden_ordering_is_pinned` FAILS and prints the actual ordering.
Paste that dict into `EXPECTED` in `test_golden.py`, then re-run:

```bash
uv run pytest tests/agent/matcher/test_golden.py -v
```

Expected: PASS (5 tests)

- [ ] **Step 6: Format, lint, commit**

```bash
uv run black lewis_api/agent/matcher tests/agent/matcher
uv run ruff check .
git add lewis_api/agent/matcher tests/agent/matcher
git commit -m "feat: match() entry point with golden-file tests over the fixture corpus"
```

---

# Phase 4 — Graph

## Task 12: Classify call

**Files:**
- Create: `lewis_api/agent/classify.py`
- Test: `tests/agent/test_classify.py`
- Delete: `lewis_api/agent/prefs.py` is **kept** for now (Task 17 removes its
  callers); do not delete it in this task.

**Interfaces:**
- Consumes: taxonomy (Task 1), `prefs_model.merge` (Task 7).
- Produces:
  - `INTENTS: tuple[str, ...]`
  - `classify(message: str, prefs: dict, llm) -> dict` with keys
    `intent`, `job_ref` (`int | None`), `prefs_stated` (dict),
    `prefs_retracted` (list[str]).

- [ ] **Step 1: Write the failing test**

```python
# tests/agent/test_classify.py
from lewis_api.agent.classify import INTENTS, classify


class FakeLLM:
    def __init__(self, payload):
        self.payload = payload

    async def structured(self, system, user, tool_name, schema):
        return self.payload


async def test_returns_intent_and_extracted_prefs():
    llm = FakeLLM(
        {
            "intent": "state_preferences",
            "prefs_stated": {
                "role_family": {"values": ["ml_engineering"], "strength": "hard"}
            },
            "prefs_retracted": [],
        }
    )
    out = await classify("I want ML roles, must be ML", {}, llm)
    assert out["intent"] == "state_preferences"
    assert out["prefs_stated"]["role_family"]["values"] == ["ml_engineering"]
    assert out["job_ref"] is None


async def test_unknown_intent_falls_back_to_state_preferences():
    llm = FakeLLM({"intent": "book_me_a_flight"})
    out = await classify("hello", {}, llm)
    assert out["intent"] == "state_preferences"


async def test_out_of_vocabulary_pref_fields_are_dropped():
    llm = FakeLLM(
        {
            "intent": "state_preferences",
            "prefs_stated": {
                "role_family": {"values": ["ml_engineering"], "strength": "hard"},
                "astrological_sign": {"values": ["leo"], "strength": "hard"},
            },
        }
    )
    out = await classify("...", {}, llm)
    assert "astrological_sign" not in out["prefs_stated"]


async def test_job_ref_survives_for_job_scoped_intents():
    llm = FakeLLM({"intent": "ask_about_job", "job_ref": 3})
    out = await classify("tell me about the third one", {}, llm)
    assert out["intent"] == "ask_about_job"
    assert out["job_ref"] == 3


async def test_all_intents_are_representable():
    for intent in INTENTS:
        out = await classify("x", {}, FakeLLM({"intent": intent}))
        assert out["intent"] == intent
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/agent/test_classify.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'lewis_api.agent.classify'`

- [ ] **Step 3: Write the implementation**

```python
# lewis_api/agent/classify.py
"""One structured call per turn: what did the user mean, and what did they say?

The LLM observes and reports; it never decides. Routing is a pure function over
this result plus current state (see agent/routing.py), which keeps every
branching decision unit-testable.
"""

import json

from lewis_api.agent import prefs_model, taxonomy

INTENTS = (
    "state_preferences",
    "request_jobs",
    "refine_from_example",
    "ask_about_job",
    "smalltalk",
    "out_of_scope",
)

_SYSTEM = (
    "You are the router for a job-search assistant. Classify the user's message "
    "into exactly one intent and extract any job preferences they expressed.\n\n"
    "intent:\n"
    "- state_preferences: describing what they want in a role\n"
    "- request_jobs: asking to see roles, or more roles\n"
    "- refine_from_example: pointing at a job you already showed "
    "('more like the second one') — set job_ref to its 1-based position\n"
    "- ask_about_job: a question about a job you already showed — set job_ref\n"
    "- smalltalk: greetings, thanks, chit-chat\n"
    "- out_of_scope: something a job-search assistant cannot do (applying on "
    "their behalf, rewriting their resume, salary negotiation coaching)\n\n"
    "Prefer an in-scope intent. Only use out_of_scope when nothing else fits.\n\n"
    "prefs_stated: only fields the user actually expressed this turn. Mark "
    "strength 'hard' for dealbreakers ('must be', 'only', 'nothing but') and "
    "'soft' for leanings ('prefer', 'ideally', 'would like').\n"
    "prefs_retracted: field names the user withdrew ('actually, not New York')."
)


def _pref_entry_schema() -> dict:
    return {
        "type": "object",
        "properties": {
            "values": {"type": "array", "items": {"type": "string"}},
            "strength": {"type": "string", "enum": ["hard", "soft"]},
        },
        "required": ["values", "strength"],
    }


def _schema() -> dict:
    return {
        "type": "object",
        "properties": {
            "intent": {"type": "string", "enum": list(INTENTS)},
            "job_ref": {"type": ["integer", "null"]},
            "prefs_stated": {
                "type": "object",
                "properties": {
                    field: _pref_entry_schema() for field in prefs_model.PREF_FIELDS
                },
            },
            "prefs_retracted": {
                "type": "array",
                "items": {"type": "string", "enum": list(prefs_model.PREF_FIELDS)},
            },
        },
        "required": ["intent"],
    }


def _clean_stated(stated: dict) -> dict:
    """Drop unknown fields, and constrain enum-backed fields to the taxonomy."""
    allowed_values = {
        "role_family": taxonomy.ROLE_FAMILIES,
        "work_mode": taxonomy.WORK_MODES,
        "seniority": taxonomy.SENIORITY,
        "skill_tags": taxonomy.SKILLS,
        "industry": taxonomy.INDUSTRIES,
    }
    out = {}
    for field, entry in (stated or {}).items():
        if field not in prefs_model.PREF_FIELDS or not isinstance(entry, dict):
            continue
        values = entry.get("values") or []
        vocab = allowed_values.get(field)
        if vocab is not None:
            values = [v for v in values if v in vocab]
        if not values:
            continue
        out[field] = {
            "values": values,
            "strength": entry.get("strength", "soft"),
        }
    return out


async def classify(message: str, prefs: dict, llm) -> dict:
    raw = await llm.structured(
        system=_SYSTEM,
        user=f"Preferences so far: {json.dumps(prefs)}\n\nUser said: {message!r}",
        tool_name="classify_turn",
        schema=_schema(),
    )
    intent = raw.get("intent")
    return {
        "intent": intent if intent in INTENTS else "state_preferences",
        "job_ref": raw.get("job_ref"),
        "prefs_stated": _clean_stated(raw.get("prefs_stated")),
        "prefs_retracted": [
            f for f in raw.get("prefs_retracted") or [] if f in prefs_model.PREF_FIELDS
        ],
    }
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/agent/test_classify.py -v`
Expected: PASS (5 tests)

- [ ] **Step 5: Format, lint, commit**

```bash
uv run black lewis_api/agent/classify.py tests/agent/test_classify.py
uv run ruff check .
git add lewis_api/agent/classify.py tests/agent/test_classify.py
git commit -m "feat: single classify call — closed intent enum plus preference extraction"
```

---

## Task 13: Routing function

**Files:**
- Create: `lewis_api/agent/routing.py`
- Test: `tests/agent/test_routing.py`

**Interfaces:**
- Consumes: `prefs_model.completeness` (Task 7), `INTENTS` (Task 12).
- Produces:
  - `COMPLETENESS_THRESHOLD: float`
  - `MAX_CONSECUTIVE_CLARIFIES: int`
  - `route(intent: str, prefs: dict, *, pending_offer: str | None, clarify_count: int, has_proposals: bool) -> str`
    returning one of `"clarify"`, `"refine"`, `"search"`, `"explain"`, `"converse"`.

- [ ] **Step 1: Write the failing test**

```python
# tests/agent/test_routing.py
import pytest

from lewis_api.agent.classify import INTENTS
from lewis_api.agent.routing import (
    MAX_CONSECUTIVE_CLARIFIES,
    route,
)

FULL = {
    "role_family": {"values": ["ml_engineering"], "strength": "hard"},
    "locations": {"values": ["San Francisco"], "strength": "soft"},
    "work_mode": {"values": ["remote"], "strength": "soft"},
}


def _route(intent, prefs=None, **kw):
    kw.setdefault("pending_offer", None)
    kw.setdefault("clarify_count", 0)
    kw.setdefault("has_proposals", False)
    return route(intent, prefs if prefs is not None else FULL, **kw)


def test_out_of_scope_and_smalltalk_go_to_converse():
    assert _route("out_of_scope") == "converse"
    assert _route("smalltalk") == "converse"


def test_job_scoped_intents_route_to_their_nodes():
    assert _route("ask_about_job") == "explain"
    assert _route("refine_from_example") == "refine"


def test_complete_preferences_go_straight_to_search():
    assert _route("state_preferences") == "search"
    assert _route("request_jobs") == "search"


def test_thin_preferences_go_to_clarify():
    assert _route("state_preferences", prefs={}) == "clarify"


def test_resume_proposals_trigger_clarify_even_when_complete():
    assert _route("state_preferences", has_proposals=True) == "clarify"


def test_a_pending_relaxation_offer_routes_to_search():
    assert _route("state_preferences", prefs={}, pending_offer="locations") == "search"


def test_clarify_gives_up_after_the_cap_and_searches_anyway():
    assert (
        _route("state_preferences", prefs={}, clarify_count=MAX_CONSECUTIVE_CLARIFIES)
        == "search"
    )


@pytest.mark.parametrize("intent", INTENTS)
def test_every_intent_produces_a_valid_branch(intent):
    assert _route(intent) in {"clarify", "refine", "search", "explain", "converse"}
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/agent/test_routing.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'lewis_api.agent.routing'`

- [ ] **Step 3: Write the implementation**

```python
# lewis_api/agent/routing.py
"""Where a turn goes. A pure function — no prompt, no LLM, fully testable."""

from lewis_api.agent import prefs_model

# Enough signal to run a search worth showing. Tunable here, not in a prompt.
COMPLETENESS_THRESHOLD = 0.55

# Ask at most this many times in a row before searching with what we have.
# Multi-fire clarify is the point; interrogation is not.
MAX_CONSECUTIVE_CLARIFIES = 2


def route(
    intent: str,
    prefs: dict,
    *,
    pending_offer: str | None,
    clarify_count: int,
    has_proposals: bool,
) -> str:
    if intent == "out_of_scope" or intent == "smalltalk":
        return "converse"
    if intent == "ask_about_job":
        return "explain"
    if intent == "refine_from_example":
        return "refine"

    # An outstanding relaxation offer means this turn is the answer to it.
    if pending_offer:
        return "search"
    if clarify_count >= MAX_CONSECUTIVE_CLARIFIES:
        return "search"
    if has_proposals:
        return "clarify"
    if prefs_model.completeness(prefs) < COMPLETENESS_THRESHOLD:
        return "clarify"
    return "search"
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/agent/test_routing.py -v`
Expected: PASS (13 tests, including the 6 parametrized cases)

- [ ] **Step 5: Format, lint, commit**

```bash
uv run black lewis_api/agent/routing.py tests/agent/test_routing.py
uv run ruff check .
git add lewis_api/agent/routing.py tests/agent/test_routing.py
git commit -m "feat: deterministic routing function over intent, completeness, and pending offer"
```

---

## Task 14: Clarify with four triggers

**Files:**
- Modify: `lewis_api/agent/clarify.py`
- Test: `tests/agent/test_clarify.py` (replace the existing file)

**Interfaces:**
- Consumes: `prefs_model` (Task 7), `suggest_prefs` (Task 8).
- Produces:
  - `clarify_reason(prefs, *, proposals, thin_results_for) -> tuple[str, str]`
    returning `(reason, detail)` where reason is one of
    `"missing_field"`, `"ambiguous_strength"`, `"resume_proposal"`, `"relaxation"`.
  - `stream_clarify_reply(user_message, prefs, reason, detail, llm)` — unchanged
    signature apart from the two new arguments.
  - `CLARIFY_TEXT` — unchanged fallback.

- [ ] **Step 1: Write the failing test**

```python
# tests/agent/test_clarify.py
from lewis_api.agent.clarify import CLARIFY_TEXT, clarify_reason, stream_clarify_reply


class FakeLLM:
    def __init__(self, chunks):
        self.chunks = chunks
        self.last_user = None

    async def stream(self, system, user):
        self.last_user = user
        for chunk in self.chunks:
            yield chunk


def test_relaxation_wins_over_every_other_reason():
    reason, detail = clarify_reason(
        {}, proposals={"role_family": {"values": ["x"], "strength": "soft"}},
        thin_results_for="locations",
    )
    assert reason == "relaxation"
    assert detail == "locations"


def test_resume_proposals_come_next():
    reason, detail = clarify_reason(
        {}, proposals={"role_family": {"values": ["ml_engineering"], "strength": "soft"}},
        thin_results_for=None,
    )
    assert reason == "resume_proposal"
    assert "ml_engineering" in detail


def test_missing_gating_field_is_reported():
    reason, detail = clarify_reason({}, proposals={}, thin_results_for=None)
    assert reason == "missing_field"
    assert "role" in detail


def test_ambiguous_strength_is_reported_when_nothing_is_missing():
    prefs = {
        "role_family": {"values": ["ml_engineering"], "strength": "soft"},
        "locations": {"values": ["SF"], "strength": "soft"},
        "work_mode": {"values": ["remote"], "strength": "soft"},
        "seniority": {"values": ["senior"], "strength": "soft"},
    }
    reason, detail = clarify_reason(prefs, proposals={}, thin_results_for=None)
    assert reason == "ambiguous_strength"


async def test_stream_passes_the_reason_into_the_prompt():
    llm = FakeLLM(["Which ", "cities?"])
    chunks = [c async for c in stream_clarify_reply("hi", {}, "missing_field", "role", llm)]
    assert "".join(chunks) == "Which cities?"
    assert "missing_field" in llm.last_user
    assert "role" in llm.last_user


def test_fallback_text_is_still_available():
    assert "seniority" in CLARIFY_TEXT
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/agent/test_clarify.py -v`
Expected: FAIL with `ImportError: cannot import name 'clarify_reason'`

- [ ] **Step 3: Rewrite `clarify.py`**

```python
# lewis_api/agent/clarify.py
"""Clarify fires for four distinct reasons, which is what lets it fire more
than once without turning into an interrogation. routing.py caps how many
times in a row it may fire.
"""

from collections.abc import AsyncIterator

from lewis_api.agent import prefs_model
from lewis_api.agent.llm import LLM

CLARIFY_TEXT = (
    "To narrow this down: which locations are you targeting, or is remote OK? "
    "And what seniority (e.g. new grad, mid, senior)?"
)

# The fields a search needs before it's worth running.
_GATING = ("role_family", "locations")

_SYSTEM = (
    "You are Lewis, a friendly job-search assistant. Ask ONE short, natural "
    "question. Briefly acknowledge what the user just said first. 1-2 "
    "sentences, conversational, no bullet points, no markdown.\n\n"
    "The reason you're asking is given as `reason`:\n"
    "- missing_field: you don't know a field you need\n"
    "- ambiguous_strength: you don't know whether something is a dealbreaker "
    "or just a preference — ask which\n"
    "- resume_proposal: their resume suggests a direction — ask whether that's "
    "what they want, or whether they're looking to move\n"
    "- relaxation: too few roles cleared their must-haves — offer to loosen "
    "the named constraint, and make clear they can also hold out\n"
    "- smalltalk: they're just chatting — reply warmly and invite them to tell "
    "you what kind of role they're after\n"
    "- out_of_scope: they asked for something you can't do (applying on their "
    "behalf, rewriting their resume, negotiation coaching) — say so plainly in "
    "one sentence, then name what you CAN do: search live postings and explain "
    "why each one fits. Invite them to rephrase if you misread them."
)


def clarify_reason(
    prefs: dict, *, proposals: dict, thin_results_for: str | None
) -> tuple[str, str]:
    """Pick the single most useful thing to ask about, highest priority first."""
    if thin_results_for:
        return "relaxation", thin_results_for
    if proposals:
        values = [v for entry in proposals.values() for v in entry["values"]]
        return "resume_proposal", ", ".join(values)

    missing = [f for f in _GATING if not prefs_model.get(prefs, f)[0]]
    if missing:
        return "missing_field", ", ".join(
            "role" if f == "role_family" else "location or remote work"
            for f in missing
        )

    soft_only = [
        f
        for f in prefs_model.PREF_FIELDS
        if prefs_model.get(prefs, f)[1] == "soft"
    ]
    if soft_only:
        return "ambiguous_strength", soft_only[0]

    return "missing_field", "seniority level"


async def stream_clarify_reply(
    user_message: str, prefs: dict, reason: str, detail: str, llm: LLM
) -> AsyncIterator[str]:
    """Yields the reply as chunks arrive. Raises on LLM failure — the caller
    falls back to CLARIFY_TEXT, since earlier chunks may already be visible."""
    user = (
        f"User just said: {user_message!r}\n\n"
        f"Preferences so far: {prefs}\n\n"
        f"reason: {reason}\n"
        f"detail: {detail}"
    )
    async for chunk in llm.stream(system=_SYSTEM, user=user):
        yield chunk
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/agent/test_clarify.py -v`
Expected: PASS (6 tests)

- [ ] **Step 5: Format, lint, commit**

```bash
uv run black lewis_api/agent/clarify.py tests/agent/test_clarify.py
uv run ruff check .
git add lewis_api/agent/clarify.py tests/agent/test_clarify.py
git commit -m "feat: clarify fires for four distinct reasons, capped by the router"
```

---

## Task 15: Narrate match records

**Files:**
- Modify: `lewis_api/agent/narrate.py`
- Test: `tests/agent/test_narrate.py` (replace the existing file)

**Interfaces:**
- Consumes: match-record shape from Task 9.
- Produces:
  - `stream_narrative_results(results, prefs, user_name, llm)` — note
    `resume_text` is **removed** from the signature; the narration works from
    match records now.
  - `stream_job_explanation(job, llm)` — for the `explain` node.
  - `fallback_text(n)` — unchanged.
  - `_compact(results)` now emits `reason_facets` and the verdict summary rather
    than an LLM-authored `reason` string.

- [ ] **Step 1: Write the failing test**

```python
# tests/agent/test_narrate.py
from lewis_api.agent.narrate import (
    _compact,
    fallback_text,
    stream_job_explanation,
    stream_narrative_results,
)

RESULT = {
    "title": "ML Engineer",
    "company": "Acme",
    "location_city": "San Francisco",
    "score": 9.5,
    "reason_facets": ["role_family", "skill_tags"],
    "match_record": {
        "role_family": {"verdict": "matched", "contribution": 5.0},
        "work_mode": {"verdict": "unknown", "contribution": -0.5},
    },
}


class FakeLLM:
    def __init__(self, chunks):
        self.chunks = chunks
        self.last_user = None

    async def stream(self, system, user):
        self.last_user = user
        for chunk in self.chunks:
            yield chunk


def test_compact_exposes_verdicts_not_an_llm_authored_reason():
    compact = _compact([RESULT])[0]
    assert compact["matched"] == ["role_family"]
    assert compact["unknown"] == ["work_mode"]
    assert "reason" not in compact


async def test_narrative_prompt_carries_the_match_record():
    llm = FakeLLM(["Found ", "one."])
    chunks = [c async for c in stream_narrative_results([RESULT], {}, "Brice", llm)]
    assert "".join(chunks) == "Found one."
    assert "role_family" in llm.last_user
    assert "Brice" in llm.last_user


async def test_empty_results_yield_the_no_results_message():
    llm = FakeLLM(["unused"])
    chunks = [c async for c in stream_narrative_results([], {}, None, llm)]
    assert "didn't find" in "".join(chunks)


async def test_explanation_streams_from_a_single_job_record():
    llm = FakeLLM(["Because ", "it matched."])
    chunks = [c async for c in stream_job_explanation(RESULT, llm)]
    assert "".join(chunks) == "Because it matched."
    assert "ML Engineer" in llm.last_user
    # The verdicts must reach the prompt — that's what makes the explanation
    # auditable rather than invented.
    assert "role_family" in llm.last_user
    assert "work_mode" in llm.last_user


def test_fallback_text_pluralizes():
    assert fallback_text(1) == "I found 1 job matching your search."
    assert fallback_text(3) == "I found 3 jobs matching your search."
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/agent/test_narrate.py -v`
Expected: FAIL with `ImportError: cannot import name 'stream_job_explanation'`

- [ ] **Step 3: Rewrite `narrate.py`**

```python
# lewis_api/agent/narrate.py
"""Narration over match records.

The LLM narrates a record it did not produce, so an explanation can't claim a
fit the matcher didn't find.
"""

import json
from collections.abc import AsyncIterator

from lewis_api.agent.llm import LLM

_SYSTEM = (
    "You are a friendly job-search assistant summarizing search results in a "
    "chat. Address the user by name. Say how many jobs you found. Call out the "
    "top result by title and company and explain why it fits, using ONLY the "
    "facets listed under 'matched' — never invent a reason. If a result has "
    "entries under 'unknown', you may note that the posting didn't say. "
    "2-4 sentences, conversational, no bullet points, no markdown."
)

_EXPLAIN_SYSTEM = (
    "Explain why this specific job was surfaced, using ONLY its match record. "
    "'matched' facets are why it ranked; 'unknown' facets are things the "
    "posting didn't state. Never invent a reason. 2-3 sentences, "
    "conversational, no markdown."
)

_NO_RESULTS = (
    "I didn't find any roles matching that this time — try broadening your "
    "criteria (location, seniority, or role type) and I'll take another look."
)


def fallback_text(n: int) -> str:
    return f"I found {n} job{'s' if n != 1 else ''} matching your search."


def _verdicts(result: dict, verdict: str) -> list[str]:
    return [
        facet
        for facet, entry in (result.get("match_record") or {}).items()
        if entry.get("verdict") == verdict
    ]


def _compact(results: list[dict]) -> list[dict]:
    return [
        {
            "title": r.get("title"),
            "company": r.get("company"),
            "location": r.get("location_city"),
            "score": r.get("score"),
            "matched": _verdicts(r, "matched"),
            "unknown": _verdicts(r, "unknown"),
        }
        for r in results
    ]


async def stream_narrative_results(
    results: list[dict], prefs: dict, user_name: str | None, llm: LLM
) -> AsyncIterator[str]:
    """Raises on LLM failure — the caller falls back to fallback_text(), since
    earlier chunks may already be visible to the user."""
    if not results:
        yield _NO_RESULTS
        return
    user = (
        f"User's name: {user_name or 'there'}\n\n"
        f"Preferences: {json.dumps(prefs)}\n\n"
        f"Results, best first:\n{json.dumps(_compact(results))}"
    )
    async for chunk in llm.stream(system=_SYSTEM, user=user):
        yield chunk


async def stream_job_explanation(result: dict, llm: LLM) -> AsyncIterator[str]:
    user = (
        f"Job: {result.get('title')} at {result.get('company')}\n"
        f"Match record:\n{json.dumps(_compact([result])[0])}"
    )
    async for chunk in llm.stream(system=_EXPLAIN_SYSTEM, user=user):
        yield chunk
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/agent/test_narrate.py -v`
Expected: PASS (5 tests)

- [ ] **Step 5: Format, lint, commit**

```bash
uv run black lewis_api/agent/narrate.py tests/agent/test_narrate.py
uv run ruff check .
git add lewis_api/agent/narrate.py tests/agent/test_narrate.py
git commit -m "refactor: narrate from match records instead of an LLM-authored reason"
```

---

## Task 16: Rebuild the graph

**Files:**
- Modify: `lewis_api/agent/state.py`, `lewis_api/agent/graph.py`
- Modify: `lewis_api/main.py` (graph construction takes a session maker, not
  `fetch_boards`/`seed`)
- Test: `tests/agent/test_graph.py` (replace the existing file)

**Interfaces:**
- Consumes: everything from Tasks 7–15.
- Produces: `build_graph(llm, session_maker, checkpointer)` and an unchanged
  `run_agent(...)` signature except that it also yields `prefs_fingerprint` and
  `match_records` on the `done` event.

**New `AgentState` fields:** `intent: str`, `job_ref: int | None`,
`pending_offer: str | None`, `clarify_count: int`, `experience: dict`,
`results: list[dict]`, `shown: list[dict]`.

- [ ] **Step 1: Update `state.py`**

```python
# lewis_api/agent/state.py — replace StructuredPrefs and AgentState
from typing import Literal, TypedDict

# Preferences are now the strength-carrying shape from agent.prefs_model:
#   {"role_family": {"values": ["ml_engineering"], "strength": "hard"}}
StructuredPrefs = dict


class Job(TypedDict, total=False):
    source: Literal["greenhouse", "ashby"]
    company: str
    external_id: str
    title: str
    location_city: str | None
    url: str
    description: str
    role_family: str
    seniority: str
    work_mode: str
    employment_type: str
    skill_tags: list[str]
    industry: str
    facets: dict


class RankedJob(Job, total=False):
    score: float
    match_record: dict
    reason_facets: list[str]


class AgentState(TypedDict, total=False):
    user_id: str
    user_name: str | None
    resume_text: str
    experience: dict
    prefs: StructuredPrefs
    served_keys: list[str]
    new_message: str

    intent: str
    job_ref: int | None
    pending_offer: str | None
    clarify_count: int

    results: list[RankedJob]
    shown: list[RankedJob]
    clarify_question: str | None
```

- [ ] **Step 2: Write the failing test**

```python
# tests/agent/test_graph.py
import pytest
from langgraph.checkpoint.memory import MemorySaver

from lewis_api.agent.graph import build_graph, run_agent


class ScriptedLLM:
    """Returns a queued payload per structured() call; fixed text for stream()."""

    def __init__(self, structured_payloads, text="Here you go."):
        self.payloads = list(structured_payloads)
        self.text = text

    async def structured(self, system, user, tool_name, schema):
        return self.payloads.pop(0)

    async def stream(self, system, user):
        yield self.text


JOB = {
    "external_id": "1", "url": "https://x.com/a/1", "title": "ML Engineer",
    "company": "Acme", "role_family": "ml_engineering", "seniority": "senior",
    "work_mode": "remote", "location_city": "San Francisco",
    "employment_type": "full_time", "skill_tags": ["python"],
    "industry": "ai_ml", "facets": {},
}


def _fake_session_maker(candidates):
    class _Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

    def maker():
        return _Session()

    return maker, candidates


async def _events(graph, message, **kw):
    return [
        e
        async for e in run_agent(
            graph,
            user_id="u1",
            resume_text="",
            experience={},
            prior_prefs=kw.pop("prefs", {}),
            served_keys=[],
            message=message,
            thread_id="u1:c1",
            user_name="Brice",
            **kw,
        )
    ]


@pytest.fixture
def graph(monkeypatch):
    maker, _ = _fake_session_maker([JOB])

    async def fake_fetch_candidates(session, prefs, *, exclude_urls, limit=500):
        return [JOB]

    import lewis_api.agent.graph as graph_module

    monkeypatch.setattr(graph_module, "fetch_candidates", fake_fetch_candidates)
    return graph_module, maker


async def test_complete_prefs_search_and_emit_results(graph):
    graph_module, maker = graph
    llm = ScriptedLLM(
        [
            {
                "intent": "request_jobs",
                "prefs_stated": {
                    "role_family": {
                        "values": ["ml_engineering"], "strength": "hard"
                    },
                    "locations": {"values": ["San Francisco"], "strength": "soft"},
                    "work_mode": {"values": ["remote"], "strength": "soft"},
                },
            }
        ]
    )
    g = graph_module.build_graph(llm, maker, MemorySaver())
    events = await _events(g, "show me ML roles in SF, remote ok")

    types = [e["type"] for e in events]
    assert "result" in types
    assert types[-1] == "done"
    result = next(e for e in events if e["type"] == "result")
    assert result["job"]["match_record"]["role_family"]["verdict"] == "matched"
    assert events[-1]["prefs_fingerprint"]


async def test_thin_preferences_clarify_instead_of_searching(graph):
    graph_module, maker = graph
    llm = ScriptedLLM([{"intent": "state_preferences", "prefs_stated": {}}])
    g = graph_module.build_graph(llm, maker, MemorySaver())
    events = await _events(g, "hi")

    types = [e["type"] for e in events]
    assert "clarify" in types
    assert "result" not in types


async def test_out_of_scope_converses_without_searching(graph):
    graph_module, maker = graph
    llm = ScriptedLLM([{"intent": "out_of_scope"}], text="I can't apply for you.")
    g = graph_module.build_graph(llm, maker, MemorySaver())
    events = await _events(g, "apply to these for me")

    types = [e["type"] for e in events]
    assert "narrative" in types
    assert "result" not in types


async def test_classify_failure_falls_back_without_erroring(graph):
    graph_module, maker = graph

    class BrokenClassify(ScriptedLLM):
        async def structured(self, system, user, tool_name, schema):
            raise RuntimeError("api down")

    g = graph_module.build_graph(BrokenClassify([]), maker, MemorySaver())
    events = await _events(g, "anything")
    assert events[-1]["type"] == "done"
```

- [ ] **Step 3: Run test to verify it fails**

Run: `uv run pytest tests/agent/test_graph.py -v`
Expected: FAIL with `TypeError: build_graph() takes 4 positional arguments but ...`

- [ ] **Step 4: Rewrite `graph.py`**

```python
# lewis_api/agent/graph.py
import logging
from collections.abc import AsyncIterator

from langgraph.config import get_stream_writer
from langgraph.graph import END, START, StateGraph

from lewis_api.agent import prefs_model
from lewis_api.agent.classify import classify
from lewis_api.agent.clarify import CLARIFY_TEXT, clarify_reason, stream_clarify_reply
from lewis_api.agent.experience import suggest_prefs
from lewis_api.agent.matcher.run import match
from lewis_api.agent.narrate import (
    fallback_text,
    stream_job_explanation,
    stream_narrative_results,
)
from lewis_api.agent.routing import route
from lewis_api.agent.state import AgentState
from lewis_api.agent.tracing import langfuse_run_config
from lewis_api.config import get_settings
from lewis_api.jobs_db.repository import fetch_candidates

logger = logging.getLogger(__name__)

_THIN_RESULTS = 3


async def _stream_text(writer, event_type, chunks_source, fallback):
    """Stream chunks, emitting deltas, and fall back if the LLM fails."""
    full = ""
    try:
        async for chunk in chunks_source:
            full += chunk
            writer({"type": f"{event_type}_delta", "text": chunk})
    except Exception:  # noqa: BLE001
        full = fallback
    if not full.strip():
        full = fallback
    return full


def build_graph(llm, session_maker, checkpointer):
    async def ingest(state: AgentState) -> dict:
        return {
            "prefs": state.get("prefs", {}),
            "clarify_count": state.get("clarify_count", 0),
        }

    async def classify_node(state: AgentState) -> dict:
        get_stream_writer()({"type": "status", "text": "Reading your message…"})
        try:
            result = await classify(state["new_message"], state.get("prefs", {}), llm)
        except Exception:  # noqa: BLE001
            # Fall back to the old rule rather than surfacing an error.
            logger.warning("classify failed; falling back", exc_info=True)
            result = {
                "intent": "request_jobs",
                "job_ref": None,
                "prefs_stated": {},
                "prefs_retracted": [],
            }
        prefs = prefs_model.merge(
            state.get("prefs", {}), result["prefs_stated"], result["prefs_retracted"]
        )
        return {
            "prefs": prefs,
            "intent": result["intent"],
            "job_ref": result["job_ref"],
        }

    def _proposals(state: AgentState) -> dict:
        """Resume-derived proposals, only while the user hasn't stated a role."""
        if prefs_model.get(state.get("prefs", {}), "role_family")[0]:
            return {}
        return suggest_prefs(state.get("experience", {}))

    def route_node(state: AgentState) -> str:
        return route(
            state.get("intent", "request_jobs"),
            state.get("prefs", {}),
            pending_offer=state.get("pending_offer"),
            clarify_count=state.get("clarify_count", 0),
            has_proposals=bool(_proposals(state)),
        )

    async def clarify_node(state: AgentState) -> dict:
        writer = get_stream_writer()
        reason, detail = clarify_reason(
            state.get("prefs", {}),
            proposals=_proposals(state),
            thin_results_for=state.get("pending_offer"),
        )
        text = await _stream_text(
            writer,
            "clarify",
            stream_clarify_reply(
                state["new_message"], state.get("prefs", {}), reason, detail, llm
            ),
            CLARIFY_TEXT,
        )
        writer({"type": "clarify", "question": text})
        return {
            "clarify_count": state.get("clarify_count", 0) + 1,
            "clarify_question": text,
            "pending_offer": detail if reason == "relaxation" else None,
        }

    async def search_node(state: AgentState) -> dict:
        writer = get_stream_writer()
        writer({"type": "status", "text": "Searching your matches…"})
        prefs = state.get("prefs", {})
        async with session_maker() as session:
            candidates = await fetch_candidates(
                session, prefs, exclude_urls=set(state.get("served_keys", []))
            )
        results = match(
            candidates,
            prefs,
            state.get("experience", {}),
            max_results=get_settings().max_results,
        )
        logger.info(
            "search funnel: candidates=%d results=%d", len(candidates), len(results)
        )
        thin = len(results) < _THIN_RESULTS
        hard_fields = [
            f for f in prefs_model.PREF_FIELDS if prefs_model.get(prefs, f)[1] == "hard"
        ]
        return {
            "results": results,
            "clarify_count": 0,
            "pending_offer": hard_fields[0] if thin and hard_fields else None,
        }

    async def respond_node(state: AgentState) -> dict:
        writer = get_stream_writer()
        results = state.get("results", [])
        writer({"type": "status", "text": "Writing up what I found…"})
        text = await _stream_text(
            writer,
            "narrative",
            stream_narrative_results(
                results, state.get("prefs", {}), state.get("user_name"), llm
            ),
            fallback_text(len(results)),
        )
        writer({"type": "narrative", "text": text})
        for job in results:
            writer({"type": "result", "job": job})
        return {"shown": results}

    async def explain_node(state: AgentState) -> dict:
        writer = get_stream_writer()
        shown = state.get("shown", [])
        index = (state.get("job_ref") or 1) - 1
        if not shown or not 0 <= index < len(shown):
            writer(
                {
                    "type": "narrative",
                    "text": "I'm not sure which role you mean — which one?",
                }
            )
            return {}
        text = await _stream_text(
            writer,
            "narrative",
            stream_job_explanation(shown[index], llm),
            "That one matched the criteria you gave me.",
        )
        writer({"type": "narrative", "text": text})
        return {}

    async def refine_node(state: AgentState) -> dict:
        """Derive preference proposals from a job the user pointed at."""
        writer = get_stream_writer()
        shown = state.get("shown", [])
        index = (state.get("job_ref") or 1) - 1
        if not shown or not 0 <= index < len(shown):
            writer(
                {
                    "type": "narrative",
                    "text": "Which of those should I use as the example?",
                }
            )
            return {}
        job = shown[index]
        proposals = {
            "role_family": {"values": [job["role_family"]], "strength": "soft"},
            "industry": {"values": [job.get("industry", "unknown")], "strength": "soft"},
            "skill_tags": {"values": job.get("skill_tags", [])[:4], "strength": "soft"},
        }
        detail = ", ".join(
            v for entry in proposals.values() for v in entry["values"]
        )
        text = await _stream_text(
            writer,
            "clarify",
            stream_clarify_reply(
                state["new_message"], state.get("prefs", {}), "resume_proposal", detail, llm
            ),
            f"Want me to weight toward {detail}?",
        )
        writer({"type": "clarify", "question": text})
        return {"clarify_question": text}

    async def converse_node(state: AgentState) -> dict:
        writer = get_stream_writer()
        intent = state.get("intent")
        fallback = (
            "That's outside what I can do — but I can search live job postings "
            "and explain why each one fits. Want me to?"
            if intent == "out_of_scope"
            else "Happy to help — tell me what kind of role you're after."
        )
        text = await _stream_text(
            writer,
            "narrative",
            stream_clarify_reply(
                state["new_message"], state.get("prefs", {}), intent, "", llm
            ),
            fallback,
        )
        writer({"type": "narrative", "text": text})
        return {}

    builder = StateGraph(AgentState)
    builder.add_node("ingest", ingest)
    builder.add_node("classify", classify_node)
    builder.add_node("clarify", clarify_node)
    builder.add_node("refine", refine_node)
    builder.add_node("search", search_node)
    builder.add_node("respond", respond_node)
    builder.add_node("explain", explain_node)
    builder.add_node("converse", converse_node)

    builder.add_edge(START, "ingest")
    builder.add_edge("ingest", "classify")
    builder.add_conditional_edges(
        "classify",
        route_node,
        {
            "clarify": "clarify",
            "refine": "refine",
            "search": "search",
            "explain": "explain",
            "converse": "converse",
        },
    )
    builder.add_edge("search", "respond")
    for terminal in ("clarify", "refine", "respond", "explain", "converse"):
        builder.add_edge(terminal, END)
    return builder.compile(checkpointer=checkpointer)


async def run_agent(
    graph,
    *,
    user_id: str,
    resume_text: str,
    experience: dict,
    prior_prefs: dict,
    served_keys: list[str],
    message: str,
    thread_id: str,
    user_name: str | None = None,
) -> AsyncIterator[dict]:
    config = {"configurable": {"thread_id": thread_id}}
    config.update(langfuse_run_config(user_id, thread_id))
    inputs = {
        "user_id": user_id,
        "resume_text": resume_text,
        "experience": experience,
        "prefs": prior_prefs,
        "served_keys": served_keys,
        "new_message": message,
        "user_name": user_name,
    }
    shown: list[dict] = []
    async for event in graph.astream(inputs, config, stream_mode="custom"):
        if event.get("type") == "result":
            shown.append(event["job"])
        yield event

    snapshot = await graph.aget_state(config)
    prefs = snapshot.values.get("prefs", {})
    yield {
        "type": "done",
        "count": len(shown),
        "served_keys": [j["url"] for j in shown],
        "match_records": {j["url"]: j.get("match_record", {}) for j in shown},
        "prefs": prefs,
        "prefs_fingerprint": prefs_model.fingerprint(prefs),
    }
```

- [ ] **Step 5: Update `main.py` graph construction**

Replace the `lifespan` body's graph construction (drop the `httpx` fetcher and
`load_seed`; drop those imports too):

```python
    app.state.agent_graph = build_graph(
        AnthropicLLM(), async_session_maker, MemorySaver()
    )
```

with `from lewis_api.db.base import async_session_maker` added to the imports.

- [ ] **Step 6: Run tests to verify they pass**

Run: `uv run pytest tests/agent/test_graph.py -v`
Expected: PASS (4 tests)

- [ ] **Step 7: Format, lint, commit**

```bash
uv run black lewis_api/agent tests/agent
uv run ruff check .
git add lewis_api/agent lewis_api/main.py tests/agent/test_graph.py
git commit -m "feat: rebuild graph around a closed intent set over the deterministic matcher"
```

---

## Task 17: Wire the chat route and delete the old pipeline

**Files:**
- Modify: `lewis_api/chat/routes.py`, `lewis_api/profile/routes.py`
- Delete: `lewis_api/agent/rank.py`, `lewis_api/agent/prefilter.py`,
  `lewis_api/agent/prefs.py`, `tests/agent/test_rank.py`,
  `tests/agent/test_prefilter.py`, `tests/agent/test_prefs.py`
- Test: `tests/test_chat.py` (update)

**Interfaces:**
- Consumes: `run_agent` (Task 16), `extract_experience` (Task 8).
- Produces: `/api/chat` persists `prefs_fingerprint` and `match_record` per
  served job; `POST /api/profile/resume` extracts experience on upload.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_chat.py — append these; keep the existing tests
from sqlalchemy import select

from lewis_api.db.models import ServedJob


async def test_served_jobs_persist_fingerprint_and_match_record(
    client, db_session, monkeypatch
):
    import lewis_api.chat.routes as chat_routes

    async def fake_run_agent(graph, **kwargs):
        yield {
            "type": "result",
            "job": {"url": "https://x.com/a/1", "title": "ML Engineer"},
        }
        yield {
            "type": "done",
            "count": 1,
            "served_keys": ["https://x.com/a/1"],
            "match_records": {
                "https://x.com/a/1": {"role_family": {"verdict": "matched"}}
            },
            "prefs": {"role_family": {"values": ["ml_engineering"], "strength": "hard"}},
            "prefs_fingerprint": "fp-abc",
        }

    monkeypatch.setattr(chat_routes, "run_agent", fake_run_agent)

    await client.post(
        "/api/auth/signup", json={"email": "a@b.com", "password": "pw12345678"}
    )
    resp = await client.post(
        "/api/chat", json={"message": "ml roles", "conversation_id": "c1"}
    )
    assert resp.status_code == 200

    served = (await db_session.scalars(select(ServedJob))).all()
    assert len(served) == 1
    assert served[0].prefs_fingerprint == "fp-abc"
    assert served[0].match_record["role_family"]["verdict"] == "matched"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_chat.py -v`
Expected: FAIL — `prefs_fingerprint` is None

- [ ] **Step 3: Update the chat route**

In `lewis_api/chat/routes.py`, replace the served-keys query so it only excludes
jobs served under the *current* fingerprint, pass `experience` into `run_agent`,
and persist the new columns.

Replace the `served_rows` block:

```python
    experience = (profile.experience if profile else {}) or {}
    current_fp = prefs_model.fingerprint(prior_prefs)
    served_rows = await session.scalars(
        select(ServedJob.job_key).where(
            ServedJob.user_id == user.id,
            ServedJob.prefs_fingerprint == current_fp,
        )
    )
```

Add `experience=experience` to the `run_agent(...)` call, and capture the new
`done` fields:

```python
            if event["type"] == "done":
                newly_served = event.get("served_keys", [])
                match_records = event.get("match_records", {})
                final_prefs = event.get("prefs", prior_prefs)
                final_fp = event.get("prefs_fingerprint", current_fp)
```

and in the write-back loop:

```python
            for key in deduped:
                write_session.add(
                    ServedJob(
                        user_id=user_id,
                        job_key=key,
                        prefs_fingerprint=final_fp,
                        match_record=match_records.get(key, {}),
                    )
                )
```

Initialize `match_records: dict = {}` and `final_fp = current_fp` alongside the
existing `newly_served`/`final_prefs` initializers, and add
`from lewis_api.agent import prefs_model` to the imports.

- [ ] **Step 4: Extract experience on resume upload**

In `lewis_api/profile/routes.py`, inside `upload_resume` after
`profile.resume_text = text`:

```python
    try:
        profile.experience = await extract_experience(text, AnthropicLLM())
        profile.experience_extracted_at = datetime.now(timezone.utc)
    except Exception:  # noqa: BLE001
        # Non-fatal: the resume is stored either way, and matching still works
        # off preferences alone until the next upload.
        logger.warning("experience extraction failed", exc_info=True)
```

with these added imports:

```python
import logging
from datetime import datetime, timezone

from lewis_api.agent.experience import extract_experience
from lewis_api.agent.llm import AnthropicLLM

logger = logging.getLogger(__name__)
```

- [ ] **Step 5: Delete the replaced modules**

```bash
git rm lewis_api/agent/rank.py lewis_api/agent/prefilter.py lewis_api/agent/prefs.py
git rm tests/agent/test_rank.py tests/agent/test_prefilter.py tests/agent/test_prefs.py
```

Then grep for stragglers and fix any remaining import:

```bash
grep -rn "agent.rank\|agent.prefilter\|agent.prefs\b" lewis_api tests scripts
```

Expected: no output.

- [ ] **Step 6: Run the full suite**

Run: `uv run pytest -q`
Expected: PASS, no failures, no errors.

- [ ] **Step 7: Format, lint, commit**

```bash
uv run black lewis_api tests scripts
uv run ruff check .
uv run pytest -q
git add -A
git commit -m "feat: wire chat route to the new pipeline; delete rank, prefilter, and prefs"
```

---

## Task 18: Live smoke test

**Files:** none created — this is a manual verification gate.

**Cost note:** this is the only step besides Task 6 that spends API budget.
Keep it to a single conversation.

- [ ] **Step 1: Start the stack**

```bash
docker compose up -d
uv run alembic upgrade head
uv run uvicorn lewis_api.main:app --reload
```

- [ ] **Step 2: Run one conversation through the web UI**

In a second terminal: `cd apps/web && pnpm dev`. Then, in the browser:

1. Sign up, upload a resume. Verify in psql that
   `SELECT experience FROM user_profiles;` is populated.
2. Say "hi" — expect a clarify question, not results.
3. State a role and location — expect results with narration that names
   specific facets.
4. Ask "why the second one?" — expect an explanation consistent with that job's
   match record.
5. Say "more like the first one" — expect a preference proposal, not a silent
   search.
6. Ask "can you apply to these for me?" — expect a graceful out-of-scope
   decline that names what it *can* do.

- [ ] **Step 3: Verify persistence**

```sql
SELECT job_key, prefs_fingerprint, match_record FROM served_jobs LIMIT 5;
```

Expected: every row has a non-null fingerprint and a populated match record.

- [ ] **Step 4: Update status.md and commit**

Record what shipped, the real seed counts from Task 6, and the observed API
spend.

```bash
git add status.md
git commit -m "docs: update status.md for the job matching redesign"
```

---

# Self-Review Notes

**Spec coverage:** taxonomy (Task 1), schema (Task 2), ingestion and
board-scoped sweep (Tasks 3, 5), Batch-shaped tagging with vocabulary
enforcement (Task 4), seed scope and fixtures (Task 6), preference strength and
fingerprint (Task 7), resume-as-evidence with proposals (Task 8), the
unknown-never-excludes table and experience-never-excludes invariant (Task 9),
indexed hard filters (Task 10), `match()` plus golden tests (Task 11), closed
intent enum (Task 12), deterministic routing with the clarify cap (Task 13),
four clarify triggers including consent-gated relaxation (Task 14), narration
over match records (Task 15), graph rebuild with classify fallback (Task 16),
fingerprint-scoped exclusion and deletions (Task 17), live verification
(Task 18).

**Known deviation from the spec:** the tagger uses the ordinary Messages API
rather than the Batch API. The spec's Batch recommendation is a cost
optimization on the same prompt and schema; `tag_untagged()` batches jobs per
call, which captures most of the saving, and moving to `messages.batches` later
is a change inside `tagger.py` with no caller impact. Flagged rather than
silently dropped — if budget is tight when Task 6 runs, do the Batch migration
first.

**Deferred items from the spec are untouched by design:** the dismiss signal,
the Postgres checkpointer, company size/stage, `/api/chat` rate limiting, and
the deployment blockers.
