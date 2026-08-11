from sqlalchemy import select

from lewis_api.agent.sources.seed import SeedEntry
from lewis_api.db.models import Job
from lewis_api.ingest import pipeline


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

    async def structured_batch(
        self, requests, tool_name, schema, *, poll_seconds=30, timeout_seconds=86_400
    ):
        self.calls += 1
        import json

        out = {}
        for custom_id, _system, user in requests:
            ids = [j["external_id"] for j in json.loads(user.split("Jobs:\n", 1)[1])]
            out[custom_id] = {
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
        return out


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

    report = await pipeline.ingest_boards(db_session, [A, B], fetch_one, FakeLLM())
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
