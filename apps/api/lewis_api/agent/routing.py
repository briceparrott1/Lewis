"""Where a turn goes. A pure function — no prompt, no LLM, fully testable."""

from lewis_api.agent import prefs_model

# Enough signal to run a search worth showing. Tunable here, not in a prompt.
COMPLETENESS_THRESHOLD = 0.55

# Ask at most this many times in a row before searching with what we have.
# Multi-fire clarify is the point; interrogation is not.
#
# This is also the backstop for every ask-once latch in the graph
# (`proposals_offered`, `offered_relaxations`): if one of them ever fails to
# latch, this cap is the only thing that lets a search through, so raising it
# lengthens that failure mode as well as the intended conversation.
MAX_CONSECUTIVE_CLARIFIES = 5


def route(
    intent: str,
    prefs: dict,
    *,
    pending_offer: str | None,
    clarify_count: int,
    has_proposals: bool,
) -> str:
    if intent == "out_of_scope" or intent == "smalltalk":
        return "converse"
    if intent == "ask_about_job":
        return "explain"
    if intent == "refine_from_example":
        return "refine"

    # An outstanding relaxation offer means this turn is the answer to it.
    if pending_offer:
        return "search"
    if clarify_count >= MAX_CONSECUTIVE_CLARIFIES:
        return "search"
    if has_proposals:
        return "clarify"
    if prefs_model.completeness(prefs) < COMPLETENESS_THRESHOLD:
        return "clarify"
    return "search"
