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


def test_unknown_job_facet_never_excludes_even_for_a_hard_pref():
    job = {**JOB, "work_mode": "unknown"}
    prefs = _pref("work_mode", ["remote"], "hard")
    assert passes_hard(job, prefs) is True
    _, record = score_job(job, prefs, {})
    assert record["work_mode"]["verdict"] == "unknown"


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

    mismatched_exp, _ = score_job(JOB, prefs, {"skills": ["sales"]})
    assert passes_hard(JOB, prefs) is True  # experience never excludes
    assert mismatched_exp <= with_exp


def test_unstated_preferences_contribute_nothing():
    _, record = score_job(JOB, {}, {})
    assert all(v["contribution"] == 0 for v in record.values())
