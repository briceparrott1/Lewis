import pytest

from lewis_api.agent.seniority import classify_relationship, filter_by_seniority


@pytest.mark.parametrize(
    "user_level,job_level,expected",
    [
        ("mid", "mid", "exact"),
        ("mid", "senior", "adjacent_above"),
        ("mid", "new_grad", "exclude"),  # one tier below
        ("mid", "staff", "exclude"),  # two tiers above
        ("mid", "intern", "exclude"),  # two tiers below
        ("mid", "unknown", "unrestricted"),
        ("mid", None, "unrestricted"),  # posting left the column NULL
        ("mid", "", "unrestricted"),
        (None, "intern", "unrestricted"),
        ([], "intern", "unrestricted"),
        # Several stated levels are alternatives: the best relationship wins,
        # and the order they arrive in must not change the answer.
        (["new_grad", "senior"], "senior", "exact"),
        (["senior", "new_grad"], "senior", "exact"),
        (["new_grad", "senior"], "mid", "adjacent_above"),
        (["senior", "new_grad"], "mid", "adjacent_above"),
        (["new_grad", "senior"], "intern", "exclude"),
        ("staff", "staff", "exact"),  # top of ladder, no tier above
        ("Senior", "senior", "exact"),  # case variance normalized
        ("mid", "New Grad", "exclude"),  # spaces normalized, one tier below
        ("senior-level", "senior", "unrestricted"),  # not a real ladder value
    ],
)
def test_classify_relationship(user_level, job_level, expected):
    assert classify_relationship(user_level, job_level) == expected


def test_filter_by_seniority_drops_only_excluded():
    ranked = [
        {"external_id": "1", "seniority": "mid"},  # exact -> kept
        {"external_id": "2", "seniority": "senior"},  # adjacent above -> kept
        {"external_id": "3", "seniority": "new_grad"},  # one below -> dropped
        {"external_id": "4", "seniority": "staff"},  # two above -> dropped
        {"external_id": "5", "seniority": "unknown"},  # kept
    ]
    out = filter_by_seniority(ranked, ["mid"])
    assert [j["external_id"] for j in out] == ["1", "2", "5"]


def test_filter_by_seniority_noop_when_prefs_unset():
    ranked = [{"external_id": "1", "seniority": "intern"}]
    out = filter_by_seniority(ranked, [])
    assert out == ranked


def test_filter_by_seniority_keeps_a_job_matching_any_stated_level():
    ranked = [
        {"external_id": "1", "seniority": "new_grad"},  # exact for new_grad
        {"external_id": "2", "seniority": "senior"},  # exact for senior
        {"external_id": "3", "seniority": "mid"},  # adjacent above new_grad
        {"external_id": "4", "seniority": "intern"},  # below both -> dropped
    ]
    kept = ["1", "2", "3"]
    assert [
        j["external_id"] for j in filter_by_seniority(ranked, ["new_grad", "senior"])
    ] == kept
    assert [
        j["external_id"] for j in filter_by_seniority(ranked, ["senior", "new_grad"])
    ] == kept


def test_filter_by_seniority_survives_a_null_job_seniority():
    """`fetch_candidates` returns nullable facet columns, so this ladder filter
    must treat an unlabeled job as unrestricted rather than raising on it.
    (Exclusion for a hard seniority preference is `passes_hard`'s job, and it
    has already dropped unlabeled jobs by the time this runs.)"""
    ranked = [{"external_id": "1", "seniority": None}, {"external_id": "2"}]
    assert filter_by_seniority(ranked, ["senior"]) == ranked
