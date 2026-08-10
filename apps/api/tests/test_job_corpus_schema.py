from datetime import UTC, datetime

from lewis_api.db.models import Company, Job, ServedJob, User, UserProfile


async def test_job_round_trips_with_facets(db_session):
    company = Company(
        name="Acme", source="greenhouse", board_token="acme", industry="devtools"
    )
    db_session.add(company)
    await db_session.flush()

    job = Job(
        company_id=company.id,
        source="greenhouse",
        external_id="1",
        url="https://boards.greenhouse.io/acme/jobs/1",
        title="Senior Backend Engineer",
        location_raw="San Francisco, CA",
        description="Go and Postgres.",
        role_family="backend_engineering",
        seniority="senior",
        work_mode="onsite",
        employment_type="full_time",
        location_city="San Francisco",
        location_country="US",
        skill_tags=["go", "postgres"],
        facets={"comp_min": 180000},
        taxonomy_version=1,
        is_open=True,
        first_seen_at=datetime.now(UTC),
        last_seen_at=datetime.now(UTC),
    )
    db_session.add(job)
    await db_session.commit()

    loaded = await db_session.get(Job, job.id)
    assert loaded.skill_tags == ["go", "postgres"]
    assert loaded.facets["comp_min"] == 180000
    assert loaded.role_family == "backend_engineering"


async def test_profile_and_served_job_carry_the_new_columns(db_session):
    user = User(email="a@b.com", password_hash="x")
    db_session.add(user)
    await db_session.flush()

    db_session.add(
        UserProfile(
            user_id=user.id,
            structured_prefs={},
            experience={"years_total": 6, "skills": ["go"]},
        )
    )
    db_session.add(
        ServedJob(
            user_id=user.id,
            job_key="https://x/1",
            prefs_fingerprint="abc123",
            match_record={"role_family": "matched"},
        )
    )
    await db_session.commit()

    profile = await db_session.get(UserProfile, user.id)
    assert profile.experience["years_total"] == 6
    served = await db_session.get(ServedJob, (user.id, "https://x/1"))
    assert served.prefs_fingerprint == "abc123"
    assert served.match_record["role_family"] == "matched"
