from lewis_api.agent.matcher.score import UNKNOWN_SENTINELS
from lewis_api.agent.state import RankedJob

LADDER = ["intern", "new_grad", "mid", "senior", "staff"]

# Most permissive first: with several stated rungs the best relationship wins,
# so a job that fits any one of them is never dropped for missing the others.
_BY_PERMISSIVENESS = ("unrestricted", "exact", "adjacent_above", "exclude")


def _normalize(value: str) -> str:
    """Normalize formatting variance (case, whitespace, hyphens) before a
    LADDER lookup. Does not coerce made-up values into real ladder entries."""
    return value.strip().lower().replace(" ", "_").replace("-", "_")


def _stated(value) -> bool:
    """True when a value carries real seniority signal.

    `UNKNOWN_SENTINELS` is the matcher's single definition of "the posting
    didn't say" — reused here so a NULL facet column (which `fetch_candidates`
    can return) is unrestricted rather than an AttributeError.
    """
    return isinstance(value, str) and value not in UNKNOWN_SENTINELS


def _relate(user_seniority: str, job_seniority: str) -> str:
    user_seniority = _normalize(user_seniority)
    job_seniority = _normalize(job_seniority)
    if job_seniority not in LADDER or user_seniority not in LADDER:
        return "unrestricted"
    diff = LADDER.index(job_seniority) - LADDER.index(user_seniority)
    if diff == 0:
        return "exact"
    if diff == 1:
        return "adjacent_above"
    return "exclude"


def classify_relationship(
    user_seniority: str | list | None, job_seniority: str | None
) -> str:
    """Classify a job's seniority relative to the user's stated level(s).

    Returns "exact", "adjacent_above", "exclude", or "unrestricted".
    "unrestricted" covers both an unset user preference and a job the posting
    never labeled -- neither case has enough signal to filter or cap on.

    Several stated levels are alternatives, not a conjunction, so the most
    favorable relationship across them wins. That also makes the answer
    independent of the order the classifier happened to list them in.
    """
    if isinstance(user_seniority, str):
        user_seniority = [user_seniority]
    levels = [v for v in (user_seniority or []) if _stated(v)]
    if not levels or not _stated(job_seniority):
        return "unrestricted"
    found = {_relate(level, job_seniority) for level in levels}
    return next(r for r in _BY_PERMISSIVENESS if r in found)


def filter_by_seniority(
    ranked: list[RankedJob], user_seniority: list
) -> list[RankedJob]:
    """Drop jobs one tier below, or 2+ tiers away, from every stated level.

    This is an exclusion, so `matcher.run` only applies it to a HARD seniority
    preference: a soft preference may move the score but must never thin the
    results.
    """
    return [
        job
        for job in ranked
        if classify_relationship(user_seniority, job.get("seniority")) != "exclude"
    ]
