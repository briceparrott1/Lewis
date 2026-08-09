"""Narration over match records.

The LLM narrates a record it did not produce, so an explanation can't claim a
fit the matcher didn't find.
"""

import json
from collections.abc import AsyncIterator

from lewis_api.agent.llm import LLM

_SYSTEM = (
    "You are a friendly job-search assistant summarizing search results in a "
    "chat. Address the user by name. Say how many jobs you found. Call out the "
    "top result by title and company and explain why it fits, using ONLY the "
    "facets listed under 'matched' — never invent a reason. If a result has "
    "entries under 'unknown', you may note that the posting didn't say. "
    "2-4 sentences, conversational, no bullet points, no markdown."
)

_EXPLAIN_SYSTEM = (
    "Explain why this specific job was surfaced, using ONLY its match record. "
    "'matched' facets are why it ranked; 'unknown' facets are things the "
    "posting didn't state. Never invent a reason. 2-3 sentences, "
    "conversational, no markdown."
)

_NO_RESULTS = (
    "I didn't find any roles matching that this time — try broadening your "
    "criteria (location, seniority, or role type) and I'll take another look."
)


def fallback_text(n: int) -> str:
    return f"I found {n} job{'s' if n != 1 else ''} matching your search."


def _verdicts(result: dict, verdict: str) -> list[str]:
    match_record = result.get("match_record")
    if not isinstance(match_record, dict):
        return []
    return [
        facet
        for facet, entry in match_record.items()
        if isinstance(entry, dict) and entry.get("verdict") == verdict
    ]


def _compact(results: list[dict]) -> list[dict]:
    return [
        {
            "title": r.get("title"),
            "company": r.get("company"),
            "location": r.get("location_city"),
            "score": r.get("score"),
            "matched": _verdicts(r, "matched"),
            "unknown": _verdicts(r, "unknown"),
        }
        for r in results
    ]


async def stream_narrative_results(
    results: list[dict], prefs: dict, user_name: str | None, llm: LLM
) -> AsyncIterator[str]:
    """Raises on LLM failure — the caller falls back to fallback_text(), since
    earlier chunks may already be visible to the user."""
    if not results:
        yield _NO_RESULTS
        return
    user = (
        f"User's name: {user_name or 'there'}\n\n"
        f"Preferences: {json.dumps(prefs)}\n\n"
        f"Results, best first:\n{json.dumps(_compact(results))}"
    )
    async for chunk in llm.stream(system=_SYSTEM, user=user):
        yield chunk


async def stream_job_explanation(result: dict, llm: LLM) -> AsyncIterator[str]:
    user = (
        f"Job: {result.get('title')} at {result.get('company')}\n"
        f"Match record:\n{json.dumps(_compact([result])[0])}"
    )
    async for chunk in llm.stream(system=_EXPLAIN_SYSTEM, user=user):
        yield chunk
