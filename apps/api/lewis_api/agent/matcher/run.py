"""Filter → score → cap. The whole matcher, in one readable pass."""

from lewis_api.agent import prefs_model
from lewis_api.agent.matcher.score import passes_hard, score_job
from lewis_api.agent.select_results import select_results
from lewis_api.agent.seniority import filter_by_seniority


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
    # Seniority is the one facet with a ladder-aware exclusion, and only a HARD
    # preference may exclude — a soft one has already moved the score and must
    # not thin the results too. The diversity caps read the levels either way;
    # they cap, they don't exclude, so a soft preference is safe there.
    levels, strength = prefs_model.get(prefs, "seniority")
    eligible = filter_by_seniority(scored, levels) if strength == "hard" else scored
    return select_results(eligible, levels, max_results)
