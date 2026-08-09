import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

from lewis_api.db.models import Company, Job
from lewis_api.jobs_db import repository

FIXTURE_PATH = Path(__file__).parents[1] / "fixtures" / "tagged_jobs.json"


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


async def _seed_hard_filter_regressions(db_session):
    """Jobs that pin the unknown-never-excludes rule for the SQL prefilter.

    `match` jobs satisfy a hard preference outright, `unknown` jobs have a
    NULL/"unknown" value for the preferred field and must still survive, and
    `mismatch` jobs have a known, different value and must be dropped. All are
    open and tagged so only the field under test decides the outcome.
    """
    company = Company(
        name="Globex", source="greenhouse", board_token="globex", industry="fintech"
    )
    db_session.add(company)
    await db_session.flush()
    now = datetime.now(UTC)
    # (external_id, role_family, location_city)
    specs = [
        ("match_family", "ml_engineering", "New York"),
        ("unknown_family", "unknown", "New York"),
        ("mismatch_family", "sales", "New York"),
        ("match_location", "sales", "San Francisco"),
        ("unknown_location", "sales", None),
        ("mismatch_location", "sales", "New York"),
    ]
    for ext, family, city in specs:
        db_session.add(
            Job(
                company_id=company.id,
                source="greenhouse",
                external_id=ext,
                url=f"https://x.com/b/{ext}",
                title="Engineer",
                role_family=family,
                seniority="senior",
                work_mode="remote",
                employment_type="full_time",
                location_city=city,
                skill_tags=["python"],
                facets={},
                taxonomy_version=1,
                is_open=True,
                first_seen_at=now,
                last_seen_at=now,
            )
        )
    await db_session.commit()


async def test_hard_role_family_keeps_unknown_and_drops_known_mismatch(db_session):
    await _seed_hard_filter_regressions(db_session)
    prefs = {"role_family": {"values": ["ml_engineering"], "strength": "hard"}}
    rows = await repository.fetch_candidates(db_session, prefs, exclude_urls=set())
    ids = {r["external_id"] for r in rows}
    # match_family: known match. unknown_family: role_family == "unknown",
    # never excludes (this is the Finding-1 regression). mismatch_family:
    # known "sales" mismatch, correctly dropped. The three location-test jobs
    # all have role_family "sales" too, so a hard role_family filter drops
    # them the same way it drops mismatch_family.
    assert ids == {"match_family", "unknown_family"}


async def test_hard_locations_keeps_unknown_and_drops_known_mismatch(db_session):
    await _seed_hard_filter_regressions(db_session)
    prefs = {"locations": {"values": ["San Francisco"], "strength": "hard"}}
    rows = await repository.fetch_candidates(db_session, prefs, exclude_urls=set())
    ids = {r["external_id"] for r in rows}
    # match_location: known match. unknown_location: location_city IS NULL,
    # never excludes (this is the Finding-1 regression — before the fix this
    # job was silently dropped, which at dev-corpus scale threw away ~86% of
    # eligible jobs). Every other seeded job has a known, different city and
    # is correctly dropped.
    assert ids == {"match_location", "unknown_location"}


async def test_limit_caps_results_in_last_seen_then_url_order(db_session):
    company = Company(
        name="Initech", source="greenhouse", board_token="initech", industry="fintech"
    )
    db_session.add(company)
    await db_session.flush()
    now = datetime.now(UTC)
    for ext, minutes_ago in [("old", 2), ("newer", 1), ("newest", 0)]:
        db_session.add(
            Job(
                company_id=company.id,
                source="greenhouse",
                external_id=ext,
                url=f"https://x.com/c/{ext}",
                title="Engineer",
                role_family="ml_engineering",
                seniority="senior",
                work_mode="remote",
                employment_type="full_time",
                location_city="San Francisco",
                skill_tags=["python"],
                facets={},
                taxonomy_version=1,
                is_open=True,
                first_seen_at=now,
                last_seen_at=now - timedelta(minutes=minutes_ago),
            )
        )
    await db_session.commit()

    rows = await repository.fetch_candidates(
        db_session, {}, exclude_urls=set(), limit=2
    )

    assert [r["external_id"] for r in rows] == ["newest", "newer"]


async def test_row_shape_matches_the_committed_fixture_exactly(db_session):
    await _seed(db_session)
    rows = await repository.fetch_candidates(db_session, {}, exclude_urls=set())
    fixture = json.loads(FIXTURE_PATH.read_text())
    assert set(rows[0].keys()) == set(fixture[0].keys())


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
