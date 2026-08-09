# lewis_api/agent/classify.py
"""One structured call per turn: what did the user mean, and what did they say?

The LLM observes and reports; it never decides. Routing is a pure function over
this result plus current state (see agent/routing.py), which keeps every
branching decision unit-testable.
"""

import json

from lewis_api.agent import prefs_model, taxonomy

INTENTS = (
    "state_preferences",
    "request_jobs",
    "refine_from_example",
    "ask_about_job",
    "smalltalk",
    "out_of_scope",
)

_SYSTEM = (
    "You are the router for a job-search assistant. Classify the user's message "
    "into exactly one intent and extract any job preferences they expressed.\n\n"
    "intent:\n"
    "- state_preferences: describing what they want in a role\n"
    "- request_jobs: asking to see roles, or more roles\n"
    "- refine_from_example: pointing at a job you already showed "
    "('more like the second one') — set job_ref to its 1-based position\n"
    "- ask_about_job: a question about a job you already showed — set job_ref\n"
    "- smalltalk: greetings, thanks, chit-chat\n"
    "- out_of_scope: something a job-search assistant cannot do (applying on "
    "their behalf, rewriting their resume, salary negotiation coaching)\n\n"
    "Prefer an in-scope intent. Only use out_of_scope when nothing else fits.\n\n"
    "prefs_stated: only fields the user actually expressed this turn. Mark "
    "strength 'hard' for dealbreakers ('must be', 'only', 'nothing but') and "
    "'soft' for leanings ('prefer', 'ideally', 'would like').\n"
    "prefs_retracted: field names the user withdrew ('actually, not New York')."
)


def _pref_entry_schema() -> dict:
    return {
        "type": "object",
        "properties": {
            "values": {"type": "array", "items": {"type": "string"}},
            "strength": {"type": "string", "enum": ["hard", "soft"]},
        },
        "required": ["values", "strength"],
    }


def _schema() -> dict:
    return {
        "type": "object",
        "properties": {
            "intent": {"type": "string", "enum": list(INTENTS)},
            "job_ref": {"type": ["integer", "null"]},
            "prefs_stated": {
                "type": "object",
                "properties": {
                    field: _pref_entry_schema() for field in prefs_model.PREF_FIELDS
                },
            },
            "prefs_retracted": {
                "type": "array",
                "items": {"type": "string", "enum": list(prefs_model.PREF_FIELDS)},
            },
        },
        "required": ["intent"],
    }


def _clean_stated(stated: dict) -> dict:
    """Drop unknown fields, and constrain enum-backed fields to the taxonomy."""
    allowed_values = {
        "role_family": taxonomy.ROLE_FAMILIES,
        "work_mode": taxonomy.WORK_MODES,
        "seniority": taxonomy.SENIORITY,
        "skill_tags": taxonomy.SKILLS,
        "industry": taxonomy.INDUSTRIES,
    }
    if not isinstance(stated, dict):
        stated = {}
    out = {}
    for field, entry in stated.items():
        if field not in prefs_model.PREF_FIELDS or not isinstance(entry, dict):
            continue
        values = entry.get("values")
        if not isinstance(values, list):
            values = []
        vocab = allowed_values.get(field)
        if vocab is not None:
            values = [v for v in values if v in vocab]
        if not values:
            continue
        out[field] = {
            "values": values,
            "strength": entry.get("strength", "soft"),
        }
    return out


async def classify(message: str, prefs: dict, llm) -> dict:
    """Report this turn's intent and stated/retracted preferences.

    `job_ref` is passed through verbatim from the model, unvalidated — it is
    not guaranteed to be an `int | None` matching an actually-shown job.
    Bounds-checking it against what was shown is routing's job (Task 13/16),
    not this function's.
    """
    raw = await llm.structured(
        system=_SYSTEM,
        user=f"Preferences so far: {json.dumps(prefs)}\n\nUser said: {message!r}",
        tool_name="classify_turn",
        schema=_schema(),
    )
    intent = raw.get("intent")
    return {
        "intent": intent if intent in INTENTS else "state_preferences",
        "job_ref": raw.get("job_ref"),
        "prefs_stated": _clean_stated(raw.get("prefs_stated")),
        "prefs_retracted": [
            f for f in raw.get("prefs_retracted") or [] if f in prefs_model.PREF_FIELDS
        ],
    }
