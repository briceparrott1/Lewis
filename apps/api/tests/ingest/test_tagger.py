from datetime import UTC, datetime

from sqlalchemy import select

from lewis_api.agent.taxonomy import TAXONOMY_VERSION
from lewis_api.db.models import Company, Job
from lewis_api.ingest import tagger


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


async def _seed_jobs(db_session, n: int, *, company_name: str = "Acme"):
    company = Company(
        name=company_name,
        source="greenhouse",
        board_token=company_name.lower(),
        industry="devtools",
    )
    db_session.add(company)
    await db_session.flush()
    now = datetime.now(UTC)
    jobs = []
    for i in range(n):
        job = Job(
            company_id=company.id,
            source="greenhouse",
            external_id=str(i),
            url=f"https://x.com/{company_name}/{i}",
            title="Backend Engineer",
            description="Go.",
            first_seen_at=now,
            last_seen_at=now,
        )
        db_session.add(job)
        jobs.append(job)
    await db_session.commit()
    return jobs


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


async def test_apply_tags_scoped_to_batch_ignores_cross_company_external_id_clash(
    db_session,
):
    """external_id is only unique per board. Two companies can each post a job
    with external_id "1" — a tag produced for one must never land on the
    other, even though a naive external_id lookup would find both."""
    now = datetime.now(UTC)

    def _job(company, external_id):
        return Job(
            company_id=company.id,
            source="greenhouse",
            external_id=external_id,
            url=f"https://x.com/{company.name}/{external_id}",
            title="Backend Engineer",
            description="Go.",
            first_seen_at=now,
            last_seen_at=now,
        )

    company_a = Company(
        name="Acme", source="greenhouse", board_token="acme", industry="devtools"
    )
    company_b = Company(
        name="Globex", source="greenhouse", board_token="globex", industry="devtools"
    )
    db_session.add_all([company_a, company_b])
    await db_session.flush()
    job_a = _job(company_a, "1")
    job_b = _job(company_b, "1")
    db_session.add_all([job_a, job_b])
    await db_session.commit()

    tags = [
        {
            "external_id": "1",
            "role_family": "backend_engineering",
            "seniority": "senior",
            "work_mode": "remote",
            "employment_type": "full_time",
            "skill_tags": ["go"],
        }
    ]

    count = await tagger.apply_tags(db_session, [job_a], tags)
    assert count == 1

    await db_session.refresh(job_a)
    await db_session.refresh(job_b)
    assert job_a.role_family == "backend_engineering"
    assert job_a.taxonomy_version == TAXONOMY_VERSION
    assert job_b.role_family is None
    assert job_b.taxonomy_version is None
