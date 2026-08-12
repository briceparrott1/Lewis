"""Projects raw postings into the shared taxonomy.

Runs at ingest time, never on the request path. Values the LLM invents are
coerced to `unknown` (or dropped, for skills) rather than trusted — the
taxonomy is the contract, and this is where it's enforced.
"""

import json
import logging
import uuid
from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from lewis_api.agent import taxonomy
from lewis_api.db.models import Job

logger = logging.getLogger(__name__)

_SYSTEM = (
    "Tag each job posting with facets drawn ONLY from the allowed values in the "
    "schema. Use 'unknown' when the posting gives no clear signal — never guess. "
    "skill_tags: include only skills the posting explicitly mentions. "
    "Return one entry per job, echoing its external_id.\n\n"
    + taxonomy.LOCATION_FORMAT
    + "\nFor location fields specifically, return null only when the posting "
    "truly gives no signal — do not omit the field."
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
    """Project a batch of jobs into the tagger's input payload.

    `compensation` is here because the schema asks for comp_min/comp_max and
    the Ashby fetcher pays to request it (`?includeCompensation=true`) — it was
    fetched, stored, and then never shown to the model, which is why `facets`
    came back empty on every job.

    `description` is not truncated here. `posting_to_row` already caps it at
    8,000 characters when the row is stored, and comp, visa, and
    years-of-experience language usually appears late in a posting, so a
    second slice here just hides the fields the schema is asking for.
    """
    compact = [
        {
            "external_id": j.external_id,
            "title": j.title,
            "location": j.location_raw,
            "compensation": j.compensation_raw,
            "description": j.description or "",
        }
        for j in jobs
    ]
    return _SYSTEM, "Jobs:\n" + json.dumps(compact)


def _clean_location(value) -> str | None:
    """Coerce one free-text location field to a trimmed string or None.

    The enum fields are coerced to "unknown" and skill_tags is filtered against
    the taxonomy; location had no equivalent, so a non-string survived `_clean`
    and failed at commit() instead — taking the whole batch's tags with it.
    Casing is left alone: both `matcher.score._verdict` and the SQL prefilter
    case-fold, so it only affects display.
    """
    if not isinstance(value, str):
        return None
    return value.strip() or None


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
        out[field] = _clean_location(tag.get(field))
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
    written while aborting the rest — nothing has been touched when it raises.

    A failure in the commit itself is different, and the caller (`tag_jobs`)
    does roll back for it: a failed commit poisons the session's transaction
    for every batch that follows. That rollback expires this batch's `jobs`,
    which is safe only because `tag_jobs` discards them immediately and loads
    the next batch fresh — do not start reading attributes off `jobs` after a
    failed batch.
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


def _batch_pending_ids(
    pending: list[tuple[uuid.UUID, str]], batch_size: int
) -> list[list[uuid.UUID]]:
    """Split `pending` (job id, external_id) pairs into batches of at most
    `batch_size` ids, never putting two ids with the same external_id in the
    same batch.

    external_id is only unique per board, so two companies' postings can
    share one. If such a pair landed in the same LLM call, `apply_tags`
    couldn't tell them apart and would have to drop the tag for both — and
    since both would keep a stale taxonomy_version, they'd collide the same
    way on every future run. Guaranteeing uniqueness per batch here means
    every job tags correctly on its first run instead.
    """
    batches: list[list[tuple[uuid.UUID, str]]] = []
    for item in pending:
        _, external_id = item
        last = batches[-1] if batches else None
        if last is not None and len(last) < batch_size:
            ids_in_batch = {eid for _, eid in last}
            if external_id not in ids_in_batch:
                last.append(item)
                continue
        batches.append([item])
    return [[job_id for job_id, _ in batch] for batch in batches]


async def tag_untagged(
    session: AsyncSession,
    llm,
    *,
    batch_size: int = 20,
    limit: int | None = None,
) -> tuple[int, int]:
    """Tag every job whose taxonomy_version is stale. Returns (tagged, failed).

    Submitted as one Message Batch — half price, and tagging has no latency
    requirement. Fail-open is unchanged: a request that doesn't come back
    leaves its rows at their stale version to retry on the next run.

    Only (id, external_id) pairs are loaded up front — enough to batch
    without collisions — and each batch's `Job` rows are loaded fresh right
    before use. That keeps a failed batch's rollback (see below) from
    reaching rows that belong to a batch still to come, since those rows
    haven't been loaded into the session yet.
    """
    id_query = select(Job.id, Job.external_id).where(
        (Job.taxonomy_version.is_(None))
        | (Job.taxonomy_version < taxonomy.TAXONOMY_VERSION)
    )
    if limit is not None:
        # A capped run is a sample the operator uses to gate the full
        # budget on — heap order would hand back 2-3 boards' worth of jobs
        # instead of a representative slice, and a sample that isn't
        # representative can't gate a budget decision. The uncapped path
        # skips the sort cost since it takes every pending row anyway.
        id_query = id_query.order_by(func.random()).limit(limit)
    pending = [(row.id, row.external_id) for row in await session.execute(id_query)]
    logger.info(
        "tag_untagged: %d pending job(s), tagging to taxonomy_version=%d",
        len(pending),
        taxonomy.TAXONOMY_VERSION,
    )

    schema = {
        "type": "object",
        "properties": {"tags": {"type": "array", "items": taxonomy.job_facet_schema()}},
        "required": ["tags"],
    }

    id_batches = _batch_pending_ids(pending, batch_size)
    ids_by_batch: dict[str, list[uuid.UUID]] = {}
    requests: list[tuple[str, str, str]] = []
    for index, id_batch in enumerate(id_batches):
        jobs = list(await session.scalars(select(Job).where(Job.id.in_(id_batch))))
        if not jobs:
            continue
        custom_id = f"batch-{index}"
        ids_by_batch[custom_id] = id_batch
        system, user = build_batch_prompt(jobs)
        requests.append((custom_id, system, user))

    if not requests:
        # Nothing pending. Guarantees zero LLM interaction rather than
        # relying on `llm.structured_batch` to short-circuit an empty list
        # itself.
        return 0, 0

    try:
        results = await llm.structured_batch(
            requests, tool_name="tag_jobs", schema=schema
        )
    except Exception:
        # Fail open for the whole submission: nothing was written, so every
        # row keeps its stale version and retries on the next run. This can
        # raise after submission too — during polling or result collection —
        # in which case the batch was already submitted and billed, and a
        # naive rerun pays for it twice.
        logger.warning(
            "batch processing failed (%d requests) — if this happened after "
            "submission (polling or result collection), the batch may "
            "already be billed; rerunning will resubmit and pay again",
            len(requests),
            exc_info=True,
        )
        return 0, sum(len(ids) for ids in ids_by_batch.values())

    tagged = failed = 0
    for custom_id, id_batch in ids_by_batch.items():
        result = results.get(custom_id)
        if result is None:
            # Errored, expired, or canceled. Leave the rows stale.
            failed += len(id_batch)
            continue
        try:
            # Reloaded fresh here, inside this try, rather than reused from
            # the prompt-building loop above: a rollback below expires every
            # ORM object already loaded into the session, including rows for
            # batches still to come, and this reload's own autoflush can be
            # where a prior batch's staged write actually fails. Loading
            # here — not before the try — keeps both inside the catch.
            jobs = list(await session.scalars(select(Job).where(Job.id.in_(id_batch))))
            applied = await apply_tags(session, jobs, result.get("tags", []))
            tagged += applied
            # `apply_tags` returns fewer than `len(id_batch)` when the model
            # omits or mismatches some jobs in the request (e.g. output
            # truncation) — those rows stay stale and must still be counted,
            # or `tagged + failed` silently undercounts `pending`.
            failed += len(id_batch) - applied
        except Exception:
            # The commit itself can fail and poison the transaction for every
            # batch that follows. Roll back so the session comes out usable.
            await session.rollback()
            failed += len(id_batch)
            logger.warning(
                "tagging batch failed: could not apply tags (%d jobs)",
                len(id_batch),
                exc_info=True,
            )
    return tagged, failed
