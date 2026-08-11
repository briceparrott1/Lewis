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
    # Without this, `jobs_tagged` alone reads the same whether the run tagged
    # everything or only what didn't fail.
    jobs_tag_failed: int = 0


async def ingest_boards(
    session: AsyncSession,
    entries: list[SeedEntry],
    fetch_one,
    llm,
    *,
    batch_size: int = 20,
    max_tag: int | None = None,
) -> IngestReport:
    report = IngestReport()
    swept_company_ids: list = []
    seen_urls: set[str] = set()

    for entry in entries:
        company_id = await repository.upsert_company(session, entry)
        try:
            postings = await fetch_one(entry)
        except Exception:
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
    report.jobs_tagged, report.jobs_tag_failed = await tag_untagged(
        session, llm, batch_size=batch_size, limit=max_tag
    )
    return report
