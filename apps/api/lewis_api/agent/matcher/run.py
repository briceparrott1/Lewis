"""Filter → score → cap. The whole matcher, in one readable pass."""

from lewis_api.agent.matcher.score import passes_hard, score_job
from lewis_api.agent.select_results import select_results
from lewis_api.agent.seniority import filter_by_seniority


def _flatten_prefs_for_caps(prefs: dict) -> dict:
    """select_results/seniority still read the flat legacy shape."""
    from lewis_api.agent import prefs_model

    values, _ = prefs_model.get(prefs, "seniority")
    return {"seniority": values[0] if values else None}


def match(
    candidates: list[dict],
    prefs: dict,
    experience: dict,
    *,
    max_results: int,
) -> list[dict]:
    scored = []
    for job in candidates:
        if not passes_hard(job, prefs):
            continue
        score, record = score_job(job, prefs, experience)
        scored.append(
            {
                **job,
                "score": score,
                "match_record": record,
                "reason_facets": [
                    f for f, v in record.items() if v["contribution"] > 0
                ],
            }
        )

    scored.sort(key=lambda j: (-j["score"], j["url"]))
    legacy_prefs = _flatten_prefs_for_caps(prefs)
    eligible = filter_by_seniority(scored, legacy_prefs)
    return select_results(eligible, legacy_prefs, max_results)
