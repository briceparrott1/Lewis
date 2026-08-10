import logging
from datetime import UTC, datetime

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from lewis_api.agent import prefs_model, taxonomy
from lewis_api.agent.matcher.score import UNKNOWN_SENTINELS
from lewis_api.agent.sources.seed import SeedEntry
from lewis_api.db.models import Company, Job

logger = logging.getLogger(__name__)


async def upsert_company(session: AsyncSession, entry: SeedEntry):
    existing = await session.scalar(
        select(Company).where(
            Company.source == entry.source, Company.board_token == entry.board_token
        )
    )
    now = datetime.now(UTC)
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

    `rows` is deduped by `url` first, keeping the last occurrence. Postgres
    forbids a single `ON CONFLICT DO UPDATE` statement from affecting the same
    row twice, so duplicate URLs within one call (pagination overlap, or two
    `external_id`s that normalize to the same URL) would otherwise raise
    `CardinalityViolationError`.
    """
    if not rows:
        return 0
    deduped = list({r["url"]: r for r in rows}.values())
    now = datetime.now(UTC)
    stmt = insert(Job).values(
        [
            {**r, "first_seen_at": now, "last_seen_at": now, "is_open": True}
            for r in deduped
        ]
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
    return len(deduped)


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


# The scalar (text-column) subset of score.UNKNOWN_SENTINELS: `[]` is only
# meaningful for list facets like skill_tags, which never reach this query, so
# it's dropped here rather than passed into a text-column IN(...).
_SCALAR_UNKNOWN = [
    v for v in UNKNOWN_SENTINELS if v is not None and not isinstance(v, list)
]


def _fold(value):
    """Case-fold a preference value for comparison. Non-strings pass through
    unchanged — the classifier only emits strings today, but a stray non-string
    value must not raise `.lower()`'s AttributeError."""
    return value.lower() if isinstance(value, str) else value


def _matches_or_unknown(column, values):
    """Keep rows matching `values` case-insensitively, plus rows where the
    facet is unknown.

    Mirrors matcher.score._verdict exactly: that function lowercases both
    sides before comparing (see its dedicated
    test_locations_matches_free_text_city_case_insensitively), so this must
    too, or SQL would again silently drop rows the Python layer keeps — this
    time on casing rather than nullness. Folding is applied uniformly rather
    than only to location_city: the closed-taxonomy facets (role_family) are
    already lowercase, so folding them is a harmless no-op, and uniformity
    means a future facet added here can't reintroduce the asymmetry.

    Tradeoff: `func.lower(column)` cannot use ix_jobs_role_family or
    ix_jobs_location_city. `EXPLAIN (ANALYZE, BUFFERS)` on the real corpus
    shows the plan falling back to an Index Scan on ix_jobs_taxonomy_version
    (2,560 rows in, 321 out) with the `lower(...)` comparisons applied as a
    post-scan Filter — so the facet indexes are built but never used. Harmless
    at today's scale. A functional index isn't added here — schema changes
    were scoped to Task 2, not this task — so whoever profiles this later
    should know those indexes exist but aren't hit.
    """
    folded = [_fold(v) for v in values]
    return (
        func.lower(column).in_(folded)
        | column.is_(None)
        | func.lower(column).in_(_SCALAR_UNKNOWN)
    )


# The job columns a candidate row carries. `source` is here because a saved
# job requires it (schemas.SavedJobIn) — a result the user can't save is a
# result that 422s.
_ROW_FIELDS = (
    "source",
    "external_id",
    "url",
    "title",
    "role_family",
    "seniority",
    "work_mode",
    "employment_type",
    "location_city",
    "location_region",
    "location_country",
    "skill_tags",
    "facets",
    "taxonomy_version",
)


async def fetch_candidates(
    session: AsyncSession,
    prefs: dict,
    *,
    exclude_urls: set[str],
    limit: int = 5000,
) -> list[dict]:
    """Open, tagged jobs narrowed by the cheap indexed hard filters.

    Only role_family and location_city are pushed into SQL. Everything else is
    enforced by matcher.score.passes_hard(), so the unknown-never-excludes rule
    lives in exactly one place — `_matches_or_unknown` mirrors it rather than
    reimplementing it, so a SQL hard filter never drops a job just because the
    posting didn't say.

    Ordered by `last_seen_at DESC, url` so that when `limit` does cut the
    result set, the cut is deterministic (freshest postings first) and
    reproducible run-to-run, rather than arbitrary heap-scan order. `url` is
    UNIQUE, so it makes the ordering total. This is still a relevance-blind
    cut: the highest-scoring job for a given user is not necessarily among the
    freshest, so `limit` should stay comfortably above the tagged+open corpus
    size rather than relied on as a relevance filter. A warning is logged
    when a query returns exactly `limit` rows, since that's the only signal
    that the cut is starting to bind.

    Only the `_ROW_FIELDS` columns are selected, not whole `Job` entities:
    `description` alone is ~5 MB across an unfiltered candidate set, and every
    byte of it was being hydrated and then dropped.

    The hard-filter comparisons in `_matches_or_unknown` are case-insensitive
    (`func.lower(...)`), which also means they can't use ix_jobs_role_family
    or ix_jobs_location_city — see that function's docstring for why that
    tradeoff is accepted rather than worked around with a new index.
    """
    columns = [getattr(Job, f) for f in _ROW_FIELDS]
    query = (
        select(*columns, Company.name, Company.industry)
        .join(Company, Job.company_id == Company.id)
        .where(
            Job.is_open.is_(True),
            Job.taxonomy_version == taxonomy.TAXONOMY_VERSION,
        )
    )

    families, strength = prefs_model.get(prefs, "role_family")
    if families and strength == "hard":
        query = query.where(_matches_or_unknown(Job.role_family, families))

    cities, strength = prefs_model.get(prefs, "locations")
    if cities and strength == "hard":
        query = query.where(_matches_or_unknown(Job.location_city, cities))

    if exclude_urls:
        query = query.where(Job.url.notin_(exclude_urls))

    query = query.order_by(Job.last_seen_at.desc(), Job.url)
    rows = (await session.execute(query.limit(limit))).all()
    if len(rows) == limit:
        logger.warning(
            "fetch_candidates hit its limit (%d rows) — the tagged+open "
            "corpus may have grown past what this query safely returns; "
            "consider raising `limit`.",
            limit,
        )
    return [
        {**dict(zip(_ROW_FIELDS, job)), "company": name, "industry": industry}
        for *job, name, industry in rows
    ]
