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
    out["skill_tags"] = [s for s in tag.get("skill_tags") or [] if s in taxonomy.SKILLS]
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
    """
    by_external_id: dict[str, list[Job]] = {}
    for job in jobs:
        by_external_id.setdefault(job.external_id, []).append(job)

    now = datetime.now(UTC)
    count = 0
    for tag in tags:
        matches = by_external_id.get(tag.get("external_id"), [])
        if len(matches) != 1:
            if len(matches) > 1:
                logger.warning(
                    "ambiguous external_id %r in batch; skipping",
                    tag.get("external_id"),
                )
            continue
        job = matches[0]
        cleaned = _clean(tag)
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
        "properties": {"tags": {"type": "array", "items": taxonomy.job_facet_schema()}},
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
        except Exception:
            # Fail open: these rows keep a stale version and retry next run.
            logger.warning("tagging batch failed (%d jobs)", len(batch), exc_info=True)
            continue
        tagged += await apply_tags(session, batch, result.get("tags", []))
    return tagged
