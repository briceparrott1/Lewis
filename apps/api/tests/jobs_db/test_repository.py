from datetime import UTC, datetime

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


class _FakeClock:
    """Stand-in for the `datetime` name in `repository`, yielding one fixed
    instant per `now()` call so tests can observe `last_seen_at` actually
    advancing across two `upsert_jobs` calls, instead of both landing on
    whatever `datetime.now(UTC)` happens to return in real time."""

    def __init__(self, instants):
        self._instants = iter(instants)

    def now(self, _tz):
        return next(self._instants)


async def test_upsert_is_idempotent_and_refreshes_last_seen(db_session, monkeypatch):
    company_id = await repository.upsert_company(db_session, ENTRY)
    rows = [posting_to_row(_posting("1", "https://x.com/a/1"), company_id)]

    # Patched after upsert_company (which also reads the clock once) so the
    # two instants below map onto the two upsert_jobs calls being tested.
    t1 = datetime(2026, 1, 1, tzinfo=UTC)
    t2 = datetime(2026, 1, 2, tzinfo=UTC)
    monkeypatch.setattr(repository, "datetime", _FakeClock([t1, t2]))

    assert await repository.upsert_jobs(db_session, rows) == 1
    first_last_seen = await db_session.scalar(select(Job.last_seen_at))
    assert first_last_seen == t1

    assert await repository.upsert_jobs(db_session, rows) == 1

    jobs = (await db_session.scalars(select(Job))).all()
    assert len(jobs) == 1
    assert jobs[0].first_seen_at == t1, "first_seen_at must not move on conflict"
    assert jobs[0].last_seen_at == t2
    assert jobs[0].last_seen_at > first_last_seen


async def test_upsert_dedupes_duplicate_urls_within_one_call(db_session):
    """Two postings normalizing to the same URL in one `upsert_jobs` call must
    not hit Postgres's `ON CONFLICT DO UPDATE` cardinality-violation error —
    e.g. pagination overlap, or two `external_id`s for the same URL."""
    company_id = await repository.upsert_company(db_session, ENTRY)
    rows = [
        posting_to_row(_posting("1", "https://x.com/a/1"), company_id),
        posting_to_row(_posting("1-again", "https://x.com/a/1"), company_id),
    ]

    assert await repository.upsert_jobs(db_session, rows) == 1

    jobs = (await db_session.scalars(select(Job))).all()
    assert len(jobs) == 1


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
