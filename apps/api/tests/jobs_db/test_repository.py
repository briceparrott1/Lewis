from sqlalchemy import select

from lewis_api.agent.sources.seed import SeedEntry
from lewis_api.db.models import Job
from lewis_api.jobs_db import repository
from lewis_api.jobs_db.normalize import posting_to_row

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
    closed = await repository.close_missing(db_session, [acme], {"https://x.com/a/1"})
    assert closed == 1

    by_url = {j.url: j for j in (await db_session.scalars(select(Job))).all()}
    assert by_url["https://x.com/a/1"].is_open is True
    assert by_url["https://x.com/a/2"].is_open is False
    # Untouched: its company was not in the swept set.
    assert by_url["https://x.com/b/3"].is_open is True
