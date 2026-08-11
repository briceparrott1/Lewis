from lewis_api.agent.matcher.score import passes_hard, score_job

JOB = {
    "role_family": "ml_engineering",
    "seniority": "senior",
    "work_mode": "remote",
    "location_city": "San Francisco",
    "skill_tags": ["python", "pytorch"],
    "industry": "ai_ml",
    "facets": {},
}


def _pref(field, values, strength):
    return {field: {"values": values, "strength": strength}}


def test_hard_match_passes_and_scores_up():
    prefs = _pref("role_family", ["ml_engineering"], "hard")
    assert passes_hard(JOB, prefs) is True
    score, record = score_job(JOB, prefs, {})
    assert record["role_family"]["verdict"] == "matched"
    assert score > 0


def test_hard_mismatch_excludes():
    prefs = _pref("role_family", ["sales"], "hard")
    assert passes_hard(JOB, prefs) is False


def test_soft_mismatch_does_not_exclude_but_scores_down():
    prefs = _pref("role_family", ["sales"], "soft")
    assert passes_hard(JOB, prefs) is True
    matched, _ = score_job(JOB, _pref("role_family", ["ml_engineering"], "soft"), {})
    mismatched, record = score_job(JOB, prefs, {})
    assert mismatched < matched
    assert record["role_family"]["verdict"] == "mismatched"
    assert record["role_family"]["contribution"] == -2.5  # -weight / 2


def test_unknown_job_facet_excludes_under_a_hard_pref():
    # A hard preference is an absolute requirement, so an unproven facet isn't
    # good enough: unknown excludes exactly as a mismatch does. The verdict
    # stays "unknown" — only the exclusion consequence is shared.
    job = {**JOB, "work_mode": "unknown"}
    prefs = _pref("work_mode", ["remote"], "hard")
    assert passes_hard(job, prefs) is False
    _, record = score_job(job, prefs, {})
    assert record["work_mode"]["verdict"] == "unknown"


def test_unknown_job_facet_does_not_exclude_under_a_soft_pref():
    # The unchanged half of the rule: soft preferences never exclude, and an
    # unknown facet still demotes by exactly UNKNOWN_PENALTY rather than by
    # the larger mismatch penalty.
    job = {**JOB, "work_mode": "unknown"}
    prefs = _pref("work_mode", ["remote"], "soft")
    assert passes_hard(job, prefs) is True
    _, record = score_job(job, prefs, {})
    assert record["work_mode"]["verdict"] == "unknown"
    assert record["work_mode"]["contribution"] == -0.5  # -UNKNOWN_PENALTY


def test_unknown_demotes_below_a_known_match():
    prefs = _pref("work_mode", ["remote"], "soft")
    known, _ = score_job(JOB, prefs, {})
    unknown, _ = score_job({**JOB, "work_mode": "unknown"}, prefs, {})
    assert unknown < known


def test_experience_overlap_raises_score_but_never_excludes():
    prefs = _pref("role_family", ["ml_engineering"], "hard")
    without, _ = score_job(JOB, prefs, {})
    with_exp, record = score_job(JOB, prefs, {"skills": ["python", "pytorch"]})
    assert with_exp > without
    assert record["experience_skills"]["verdict"] == "matched"
    assert record["experience_skills"]["contribution"] == 3.0  # 1.5 * 2 overlap

    mismatched_exp, mismatched_record = score_job(JOB, prefs, {"skills": ["sales"]})
    assert passes_hard(JOB, prefs) is True  # experience never excludes
    assert mismatched_record["experience_skills"]["verdict"] == "mismatched"
    assert mismatched_record["experience_skills"]["contribution"] == 0.0
    # A mismatch withholds credit, it never subtracts below the no-experience case.
    assert mismatched_exp == without
    assert mismatched_exp <= with_exp


def test_locations_matches_free_text_city_case_insensitively():
    # locations is the one facet the user supplies as free text (a city
    # name) rather than a closed taxonomy value, so it's worth its own case.
    prefs = _pref("locations", ["san francisco"], "soft")
    _, record = score_job(JOB, prefs, {})
    assert record["locations"]["verdict"] == "matched"
    assert record["locations"]["contribution"] == 2.5  # +weight


def test_locations_mismatch_scores_down():
    prefs = _pref("locations", ["New York"], "soft")
    _, record = score_job(JOB, prefs, {})
    assert record["locations"]["verdict"] == "mismatched"
    assert record["locations"]["contribution"] == -1.25  # -weight / 2


def test_seniority_match_scores_up():
    prefs = _pref("seniority", ["senior"], "soft")
    _, record = score_job(JOB, prefs, {})
    assert record["seniority"]["verdict"] == "matched"
    assert record["seniority"]["contribution"] == 1.5  # +weight


def test_seniority_mismatch_scores_down():
    prefs = _pref("seniority", ["staff"], "soft")
    _, record = score_job(JOB, prefs, {})
    assert record["seniority"]["verdict"] == "mismatched"
    assert record["seniority"]["contribution"] == -0.75  # -weight / 2


def test_industry_match_scores_up():
    prefs = _pref("industry", ["ai_ml"], "soft")
    _, record = score_job(JOB, prefs, {})
    assert record["industry"]["verdict"] == "matched"
    assert record["industry"]["contribution"] == 1.0  # +weight


def test_industry_mismatch_scores_down():
    prefs = _pref("industry", ["fintech"], "soft")
    _, record = score_job(JOB, prefs, {})
    assert record["industry"]["verdict"] == "mismatched"
    assert record["industry"]["contribution"] == -0.5  # -weight / 2


def test_unstated_preferences_contribute_nothing():
    _, record = score_job(JOB, {}, {})
    assert all(v["contribution"] == 0 for v in record.values())
