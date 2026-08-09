"""Projects raw postings into the shared taxonomy.

Runs at ingest time, never on the request path. Values the LLM invents are
coerced to `unknown` (or dropped, for skills) rather than trusted — the
taxonomy is the contract, and this is where it's enforced.
"""

import json
import logging
from datetime import UTC, datetime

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
    skill_tags = tag.get("skill_tags")
    if not isinstance(skill_tags, list):
        skill_tags = []
    out["skill_tags"] = [s for s in skill_tags if s in taxonomy.SKILLS]
    for field in ("location_city", "location_region", "location_country"):
        out[field] = tag.get(field)
    out["facets"] = {f: tag[f] for f in _SPARSE_FIELDS if tag.get(f) is not None}
    return out


async def apply_tags(session: AsyncSession, jobs: list[Job], tags: list[dict]) -> int:
    """Write cleaned facets onto `jobs`, matched to `tags` by external_id.

    `jobs` must be the exact batch that produced `tags`. external_id is only
    unique per board, not globally, so matching must be scoped to the batch's
    own rows rather than re-queried by external_id — otherwise two companies
    whose postings share an external_id could get each other's facets, or a
    stale row outside the batch could be silently overwritten. When more than
    one job in the batch shares an external_id, the tag is ambiguous and is
    skipped rather than guessed.

    Every tag is cleaned before any job is mutated, so a single malformed tag
    (raising out of `_clean`) can't leave some jobs in this batch partially
    written while aborting the rest — the caller's per-batch try/except can
    treat the whole batch as not-yet-applied without needing a rollback that
    would expire (and thus break sync attribute access to) jobs in batches
    still to come.
    """
    by_external_id: dict[str, list[Job]] = {}
    for job in jobs:
        by_external_id.setdefault(job.external_id, []).append(job)

    matched: list[tuple[Job, dict]] = []
    for tag in tags:
        matches = by_external_id.get(tag.get("external_id"), [])
        if len(matches) != 1:
            if len(matches) > 1:
                logger.warning(
                    "ambiguous external_id %r in batch; skipping",
                    tag.get("external_id"),
                )
            continue
        matched.append((matches[0], _clean(tag)))

    now = datetime.now(UTC)
    for job, cleaned in matched:
        for field, value in cleaned.items():
            setattr(job, field, value)
        job.taxonomy_version = taxonomy.TAXONOMY_VERSION
        job.tagged_at = now
    await session.commit()
    return len(matched)


def _batch_pending(pending: list[Job], batch_size: int) -> list[list[Job]]:
    """Split `pending` into batches of at most `batch_size`, never putting two
    jobs with the same external_id in the same batch.

    external_id is only unique per board, so two companies' postings can
    share one. If such a pair landed in the same LLM call, `apply_tags`
    couldn't tell them apart and would have to drop the tag for both — and
    since both would keep a stale taxonomy_version, they'd collide the same
    way on every future run. Guaranteeing uniqueness per batch here means
    every job tags correctly on its first run instead.
    """
    batches: list[list[Job]] = []
    for job in pending:
        last = batches[-1] if batches else None
        if last is not None and len(last) < batch_size:
            ids_in_batch = {j.external_id for j in last}
            if job.external_id not in ids_in_batch:
                last.append(job)
                continue
        batches.append([job])
    return batches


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
        "properties": {"tags": {"type": "array", "items": taxonomy.job_facet_schema()}},
        "required": ["tags"],
    }

    tagged = 0
    for batch in _batch_pending(pending, batch_size):
        system, user = build_batch_prompt(batch)
        try:
            result = await llm.structured(
                system=system, user=user, tool_name="tag_jobs", schema=schema
            )
            tagged += await apply_tags(session, batch, result.get("tags", []))
        except Exception:
            # Fail open: these rows keep a stale version and retry next run.
            # `apply_tags` never mutates a job until every tag in the batch
            # has cleaned successfully, so there's nothing to roll back here
            # — and rolling back would expire (and break sync attribute
            # access to) jobs in batches still to come.
            logger.warning("tagging batch failed (%d jobs)", len(batch), exc_info=True)
            continue
    return tagged
