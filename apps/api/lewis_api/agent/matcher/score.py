"""Deterministic scoring over facet overlap.

Two rules carry the whole design:

  1. A HARD preference must be POSITIVELY MATCHED. It means "there is no
     situation in which I would take a job that doesn't meet this", so an
     unproven facet isn't good enough: unknown excludes exactly as a mismatch
     does. The honest cost is that a sparsely-tagged facet drops jobs that
     might have qualified but never said so — the fix for that is a better
     tagger, not a softer rule. SOFT preferences are untouched by this: they
     only ever move the score, where unknown demotes and gets labeled.
  2. Experience only ever scores. Preferences are the sole source of exclusion,
     so a two-YOE user asking for senior roles gets senior roles.
"""

from lewis_api.agent import prefs_model

# Starting weights. The golden-file tests pin the resulting behavior, so these
# are tunable later against a failing-test signal rather than guesswork.
FACET_WEIGHTS = {
    "role_family": 5.0,
    "locations": 2.5,
    "work_mode": 2.0,
    "seniority": 1.5,
    "skill_tags": 2.0,
    "industry": 1.0,
}

EXPERIENCE_SKILL_WEIGHT = 1.5
UNKNOWN_PENALTY = 0.5

# A job facet counts as "the posting didn't say" when its value is one of
# these. It earns its own verdict rather than being folded into "mismatched",
# so a match record stays honest about *why* a facet didn't count — but under
# rule 1 the two verdicts carry the same consequence for a hard preference.
# `agent.seniority` reuses this as the single definition of a known value.
UNKNOWN_SENTINELS = (None, "", "unknown", [])

# Preference field -> the job key it is compared against. Every key here must
# also be in prefs_model.PREF_FIELDS, or the classifier can never populate it.
# The sparse `facets` jsonb (comp, years, visa) is stored but not yet matched —
# adding one means adding it in both places.
_JOB_KEY = {
    "role_family": "role_family",
    "locations": "location_city",
    "work_mode": "work_mode",
    "seniority": "seniority",
    "skill_tags": "skill_tags",
    "industry": "industry",
}


def _job_value(job: dict, field: str):
    return job.get(_JOB_KEY[field])


def _verdict(job_value, wanted: list) -> str:
    if job_value in UNKNOWN_SENTINELS:
        return "unknown"
    if isinstance(job_value, list):
        # Raw set intersection, no lowercasing: safe only because both the
        # tagger and resume extractor already constrain list facets (e.g.
        # skill_tags) to taxonomy.SKILLS' lowercase vocabulary. A future
        # classifier that populates skill_tags preferences from free-form
        # text must normalize case itself, or matches will silently miss.
        return "matched" if set(job_value) & set(wanted) else "mismatched"
    lowered = {str(w).lower() for w in wanted}
    return "matched" if str(job_value).lower() in lowered else "mismatched"


def passes_hard(job: dict, prefs: dict) -> bool:
    """Require every HARD preference to be positively matched — unknown fails."""
    for field in _JOB_KEY:
        wanted, strength = prefs_model.get(prefs, field)
        if not wanted or strength != "hard":
            continue
        if _verdict(_job_value(job, field), wanted) != "matched":
            return False
    return True


def score_job(job: dict, prefs: dict, experience: dict) -> tuple[float, dict]:
    total = 0.0
    record: dict = {}

    for field, weight in FACET_WEIGHTS.items():
        wanted, _strength = prefs_model.get(prefs, field)
        if not wanted:
            record[field] = {"verdict": "unstated", "contribution": 0.0}
            continue
        verdict = _verdict(_job_value(job, field), wanted)
        if verdict == "matched":
            contribution = weight
        elif verdict == "unknown":
            contribution = -UNKNOWN_PENALTY
        else:
            contribution = -weight / 2
        total += contribution
        record[field] = {"verdict": verdict, "contribution": round(contribution, 3)}

    resume_skills = set(experience.get("skills") or [])
    overlap = resume_skills & set(job.get("skill_tags") or [])
    contribution = EXPERIENCE_SKILL_WEIGHT * len(overlap)
    total += contribution
    record["experience_skills"] = {
        "verdict": (
            "matched" if overlap else "unstated" if not resume_skills else "mismatched"
        ),
        "contribution": round(contribution, 3),
        "overlap": sorted(overlap),
    }

    return round(total, 3), record
