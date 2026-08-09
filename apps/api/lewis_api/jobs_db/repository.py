from datetime import UTC, datetime

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from lewis_api.agent import prefs_model, taxonomy
from lewis_api.agent.sources.seed import SeedEntry
from lewis_api.db.models import Company, Job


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


_ROW_FIELDS = (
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
