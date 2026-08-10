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


def _ladder_jobs():
    """One job per rung, distinct company and unknown industry, so only the
    seniority rules can remove anything (the diversity caps stay out of it)."""
    return [
        {
            **JOBS[0],
            "external_id": s,
            "url": f"u-{s}",
            "company": s,
            "industry": "unknown",
            "seniority": s,
        }
        for s in ("intern", "new_grad", "mid", "senior", "staff")
    ]


def test_soft_seniority_preference_never_excludes():
    """The design rule: soft preferences move the score, never thin results."""
    prefs = {"seniority": {"values": ["senior"], "strength": "soft"}}
    out = match(_ladder_jobs(), prefs, {}, max_results=10)
    assert {j["seniority"] for j in out} == {
        "intern",
        "new_grad",
        "mid",
        "senior",
        "staff",
    }


def test_hard_seniority_preference_still_excludes():
    prefs = {"seniority": {"values": ["senior"], "strength": "hard"}}
    out = match(_ladder_jobs(), prefs, {}, max_results=10)
    assert {j["seniority"] for j in out} == {"senior"}


def test_multi_value_seniority_is_order_independent():
    """The same preference, listed in either order, is the same preference —
    results must not depend on which value the classifier happened to emit
    first."""
    jobs = _ladder_jobs()
    forward = {"seniority": {"values": ["new_grad", "senior"], "strength": "hard"}}
    reverse = {"seniority": {"values": ["senior", "new_grad"], "strength": "hard"}}
    ids = [j["external_id"] for j in match(jobs, forward, {}, max_results=10)]
    assert ids == [j["external_id"] for j in match(jobs, reverse, {}, max_results=10)]
    # Every stated rung is honored, not just the first one. (`mid`/`staff` are
    # dropped by passes_hard as known mismatches, not by the ladder.)
    assert set(ids) == {"new_grad", "senior"}


def test_company_diversity_cap_still_applies():
    jobs = [
        {**JOBS[0], "external_id": str(i), "url": f"u{i}", "company": "A"}
        for i in range(5)
    ]
    prefs = {"role_family": {"values": ["ml_engineering"], "strength": "soft"}}
    out = match(jobs, prefs, {}, max_results=7)
    assert len(out) == 2  # COMPANY_CAP
