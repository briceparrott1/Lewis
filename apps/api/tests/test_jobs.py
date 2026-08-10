from datetime import UTC, datetime

from lewis_api.agent import taxonomy
from lewis_api.agent.graph import _for_client
from lewis_api.agent.matcher.run import match
from lewis_api.db.models import Company, Job
from lewis_api.jobs_db.repository import fetch_candidates


async def _signup(client, email="j@e.com"):
    await client.post("/api/auth/signup", json={"email": email, "password": "hunter2"})


def _job_payload():
    return {
        "source": "ashby",
        "company": "Ramp",
        "title": "Forward Deployed Engineer",
        "location": "New York",
        "url": "https://jobs.ashbyhq.com/ramp/abc",
        "score": 92,
        "reason": "Strong FDE match",
    }


async def test_save_list_delete(client):
    await _signup(client)
    save = await client.post("/api/jobs", json=_job_payload())
    assert save.status_code == 201
    job_id = save.json()["id"]

    listing = await client.get("/api/jobs")
    assert listing.status_code == 200
    assert len(listing.json()) == 1

    delete = await client.delete(f"/api/jobs/{job_id}")
    assert delete.status_code == 204

    listing2 = await client.get("/api/jobs")
    assert listing2.json() == []


async def test_saving_a_real_matcher_result_is_accepted(client, db_session):
    """The end-to-end shape check: DB row -> fetch_candidates -> match ->
    _for_client -> POST /api/jobs, with nothing hand-written in between.

    This is the test whose absence let the SPA's save button 422 for the whole
    branch — the hand-written payload above still carried the old ranker's
    fields (`source`, an int `score`), which the DB-backed pipeline no longer
    emitted.
    """
    now = datetime.now(UTC)
    company = Company(
        name="Acme", source="greenhouse", board_token="acme", industry="ai_ml"
    )
    db_session.add(company)
    await db_session.flush()
    db_session.add(
        Job(
            company_id=company.id,
            source="greenhouse",
            external_id="1",
            url="https://x.com/a/1",
            title="ML Engineer",
            role_family="ml_engineering",
            seniority="senior",
            work_mode="remote",
            employment_type="full_time",
            location_city="San Francisco",
            skill_tags=["python"],
            facets={},
            taxonomy_version=taxonomy.TAXONOMY_VERSION,
            is_open=True,
            first_seen_at=now,
            last_seen_at=now,
        )
    )
    await db_session.commit()

    prefs = {
        "role_family": {"values": ["ml_engineering"], "strength": "hard"},
        "locations": {"values": ["San Francisco"], "strength": "soft"},
    }
    candidates = await fetch_candidates(db_session, prefs, exclude_urls=set())
    results = match(candidates, prefs, {"skills": ["python"]}, max_results=5)
    assert results, "fixture job must survive the matcher"
    payload = _for_client(results[0])
    assert isinstance(payload["score"], float)  # not the old 0-100 int

    await _signup(client, "matcher@e.com")
    saved = await client.post("/api/jobs", json=payload)
    assert saved.status_code == 201, saved.text
    body = saved.json()
    assert body["source"] == "greenhouse"
    assert body["location"] == "San Francisco"
    assert body["reason"].startswith("Matches on ")
    assert body["score"] == payload["score"]


async def test_jobs_require_auth(client):
    resp = await client.get("/api/jobs")
    assert resp.status_code == 401


async def test_jobs_are_user_scoped(client):
    await _signup(client, "owner@e.com")
    await client.post("/api/jobs", json=_job_payload())
    await client.post("/api/auth/logout")
    await _signup(client, "other@e.com")
    listing = await client.get("/api/jobs")
    assert listing.json() == []
