from lewis_api.agent.matcher.run import match

JOBS = [
    {
        "external_id": "1",
        "url": "u1",
        "title": "ML Engineer",
        "company": "A",
        "role_family": "ml_engineering",
        "seniority": "senior",
        "work_mode": "remote",
        "location_city": "San Francisco",
        "skill_tags": ["python", "pytorch"],
        "industry": "ai_ml",
        "facets": {},
    },
    {
        "external_id": "2",
        "url": "u2",
        "title": "Sales Rep",
        "company": "B",
        "role_family": "sales",
        "seniority": "senior",
        "work_mode": "remote",
        "location_city": "San Francisco",
        "skill_tags": [],
        "industry": "fintech",
        "facets": {},
    },
]


def test_hard_mismatch_is_excluded_from_results():
    prefs = {"role_family": {"values": ["ml_engineering"], "strength": "hard"}}
    out = match(JOBS, prefs, {}, max_results=7)
    assert [j["external_id"] for j in out] == ["1"]


def test_results_are_sorted_by_score_descending():
    prefs = {"role_family": {"values": ["ml_engineering"], "strength": "soft"}}
    out = match(JOBS, prefs, {}, max_results=7)
    assert [j["external_id"] for j in out] == ["1", "2"]
    assert out[0]["score"] >= out[1]["score"]


def test_every_result_carries_a_match_record_and_reason_facets():
    prefs = {"role_family": {"values": ["ml_engineering"], "strength": "soft"}}
    out = match(JOBS, prefs, {}, max_results=7)
    assert out[0]["match_record"]["role_family"]["verdict"] == "matched"
    assert "role_family" in out[0]["reason_facets"]


def test_max_results_is_honored():
    prefs = {"role_family": {"values": ["ml_engineering"], "strength": "soft"}}
    assert len(match(JOBS, prefs, {}, max_results=1)) == 1


def test_company_diversity_cap_still_applies():
    jobs = [
        {**JOBS[0], "external_id": str(i), "url": f"u{i}", "company": "A"}
        for i in range(5)
    ]
    prefs = {"role_family": {"values": ["ml_engineering"], "strength": "soft"}}
    out = match(jobs, prefs, {}, max_results=7)
    assert len(out) == 2  # COMPANY_CAP
