from datetime import UTC, datetime

from lewis_api.db.models import Company, Job
from lewis_api.jobs_db import repository


async def _seed(db_session):
    company = Company(
        name="Acme", source="greenhouse", board_token="acme", industry="ai_ml"
    )
    db_session.add(company)
    await db_session.flush()
    now = datetime.now(UTC)
    specs = [
        ("1", "ml_engineering", "San Francisco", True, 1),
        ("2", "sales", "San Francisco", True, 1),
        ("3", "ml_engineering", "New York", True, 1),
        ("4", "ml_engineering", "San Francisco", False, 1),  # closed
        ("5", "ml_engineering", "San Francisco", True, None),  # untagged
    ]
    for ext, family, city, is_open, version in specs:
        db_session.add(
            Job(
                company_id=company.id,
                source="greenhouse",
                external_id=ext,
                url=f"https://x.com/a/{ext}",
                title="Engineer",
                role_family=family if version else None,
                seniority="senior",
                work_mode="remote",
                employment_type="full_time",
                location_city=city,
                skill_tags=["python"],
                facets={},
                taxonomy_version=version,
                is_open=is_open,
                first_seen_at=now,
                last_seen_at=now,
            )
        )
    await db_session.commit()


async def test_filters_on_role_family_and_excludes_closed_and_untagged(db_session):
    await _seed(db_session)
    prefs = {"role_family": {"values": ["ml_engineering"], "strength": "hard"}}
    rows = await repository.fetch_candidates(db_session, prefs, exclude_urls=set())
    ids = {r["external_id"] for r in rows}
    assert ids == {"1", "3"}  # not 2 (family), not 4 (closed), not 5 (untagged)


async def test_excluded_urls_are_dropped(db_session):
    await _seed(db_session)
    prefs = {"role_family": {"values": ["ml_engineering"], "strength": "hard"}}
    rows = await repository.fetch_candidates(
        db_session, prefs, exclude_urls={"https://x.com/a/1"}
    )
    assert {r["external_id"] for r in rows} == {"3"}


async def test_soft_role_preference_does_not_filter_in_sql(db_session):
    await _seed(db_session)
    prefs = {"role_family": {"values": ["ml_engineering"], "strength": "soft"}}
    rows = await repository.fetch_candidates(db_session, prefs, exclude_urls=set())
    assert {r["external_id"] for r in rows} == {"1", "2", "3"}


async def test_rows_carry_company_and_industry_for_the_scorer(db_session):
    await _seed(db_session)
    rows = await repository.fetch_candidates(db_session, {}, exclude_urls=set())
    assert rows[0]["company"] == "Acme"
    assert rows[0]["industry"] == "ai_ml"
