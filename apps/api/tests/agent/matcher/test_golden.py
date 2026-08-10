"""Golden-file tests over the committed corpus.

Fixed inputs, exact expected ordered job URLs. This is what deterministic
matching buys that LLM ranking could not.
"""

import pytest

from lewis_api.agent.matcher.run import match

CASES = [
    (
        "senior_backend_remote",
        {
            "role_family": {"values": ["backend_engineering"], "strength": "hard"},
            "work_mode": {"values": ["remote"], "strength": "soft"},
        },
        {"skills": ["go", "postgres"], "seniority": "senior"},
    ),
    (
        "ml_no_experience",
        {"role_family": {"values": ["ml_engineering"], "strength": "soft"}},
        {},
    ),
]


# Pinned orderings. Empty on first run — see test_golden_ordering_is_pinned.
EXPECTED: dict[str, list[str]] = {
    "senior_backend_remote": [
        "https://abnormal.ai/careers/jobs/7551263003",
        "https://job-boards.greenhouse.io/affirm/jobs/6922636003",
        "https://job-boards.greenhouse.io/affirm/jobs/6922638003",
        "https://job-boards.greenhouse.io/anthropic/jobs/4020350008",
        "https://job-boards.greenhouse.io/attentive/jobs/4120599009",
        "https://jobs.ashbyhq.com/antares/08f56bdc-bbef-4260-9ad9-1467f28481d3",
        "https://jobs.ashbyhq.com/anyscale/02ed9406-2b43-4009-a80f-2dd94e2f6e96",
    ],
    "ml_no_experience": [
        "https://careers.airbnb.com/positions/6757302",
        "https://careers.airbnb.com/positions/7005605",
        "https://job-boards.greenhouse.io/anthropic/jobs/4017331008",
        "https://job-boards.greenhouse.io/attentive/jobs/4120595009",
        "https://job-boards.greenhouse.io/beamtherapeutics/jobs/6305863002",
        "https://abnormal.ai/careers/jobs/7481102003",
        "https://abnormal.ai/careers/jobs/7490721003",
    ],
}


@pytest.mark.parametrize("name,prefs,experience", CASES, ids=lambda v: v)
def test_match_is_deterministic(name, prefs, experience, fixture_jobs):
    first = [j["url"] for j in match(fixture_jobs, prefs, experience, max_results=7)]
    second = [j["url"] for j in match(fixture_jobs, prefs, experience, max_results=7)]
    assert first == second


@pytest.mark.parametrize("name,prefs,experience", CASES, ids=lambda v: v)
def test_hard_preferences_are_never_violated(name, prefs, experience, fixture_jobs):
    from lewis_api.agent import prefs_model

    results = match(fixture_jobs, prefs, experience, max_results=7)
    wanted, strength = prefs_model.get(prefs, "role_family")
    if strength == "hard":
        assert all(j["role_family"] in wanted for j in results)


def test_golden_ordering_is_pinned(fixture_jobs):
    """Pin the exact ordering so a scoring change surfaces as a failing test.

    On first run this fails and prints the actual ordering — paste it into
    EXPECTED above and commit. That is the intended workflow.
    """
    actual = {
        name: [j["url"] for j in match(fixture_jobs, p, e, max_results=7)]
        for name, p, e in CASES
    }
    if not EXPECTED:
        pytest.fail(f"EXPECTED is empty. Paste this in and re-run:\n{actual!r}")
    assert actual == EXPECTED
