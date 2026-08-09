"""Clarify fires for four distinct reasons, which is what lets it fire more
than once without turning into an interrogation. routing.py caps how many
times in a row it may fire.
"""

from collections.abc import AsyncIterator

from lewis_api.agent import prefs_model
from lewis_api.agent.llm import LLM

CLARIFY_TEXT = (
    "To narrow this down: which locations are you targeting, or is remote OK? "
    "And what seniority (e.g. new grad, mid, senior)?"
)

# The fields a search needs before it's worth running.
_GATING = ("role_family", "locations")

_SYSTEM = (
    "You are Lewis, a friendly job-search assistant. Ask ONE short, natural "
    "question. Briefly acknowledge what the user just said first. 1-2 "
    "sentences, conversational, no bullet points, no markdown.\n\n"
    "The reason you're asking is given as `reason`:\n"
    "- missing_field: you don't know a field you need\n"
    "- ambiguous_strength: you don't know whether something is a dealbreaker "
    "or just a preference — ask which\n"
    "- resume_proposal: their resume suggests a direction — ask whether that's "
    "what they want, or whether they're looking to move\n"
    "- relaxation: too few roles cleared their must-haves — offer to loosen "
    "the named constraint, and make clear they can also hold out\n"
    "- smalltalk: they're just chatting — reply warmly and invite them to tell "
    "you what kind of role they're after\n"
    "- out_of_scope: they asked for something you can't do (applying on their "
    "behalf, rewriting their resume, negotiation coaching) — say so plainly in "
    "one sentence, then name what you CAN do: search live postings and explain "
    "why each one fits. Invite them to rephrase if you misread them."
)


def clarify_reason(
    prefs: dict, *, proposals: dict, thin_results_for: str | None
) -> tuple[str, str]:
    """Pick the single most useful thing to ask about, highest priority first."""
    if thin_results_for:
        return "relaxation", thin_results_for
    if proposals:
        values = [v for entry in proposals.values() for v in entry["values"]]
        return "resume_proposal", ", ".join(values)

    missing = [f for f in _GATING if not prefs_model.get(prefs, f)[0]]
    if missing:
        return "missing_field", ", ".join(
            "role" if f == "role_family" else "location or remote work" for f in missing
        )

    soft_only = [
        f for f in prefs_model.PREF_FIELDS if prefs_model.get(prefs, f)[1] == "soft"
    ]
    if soft_only:
        return "ambiguous_strength", soft_only[0]

    return "missing_field", "seniority level"


async def stream_clarify_reply(
    user_message: str, prefs: dict, reason: str, detail: str, llm: LLM
) -> AsyncIterator[str]:
    """Yields the reply as chunks arrive. Raises on LLM failure — the caller
    falls back to CLARIFY_TEXT, since earlier chunks may already be visible."""
    user = (
        f"User just said: {user_message!r}\n\n"
        f"Preferences so far: {prefs}\n\n"
        f"reason: {reason}\n"
        f"detail: {detail}"
    )
    async for chunk in llm.stream(system=_SYSTEM, user=user):
        yield chunk
