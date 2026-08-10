from typing import Literal, TypedDict

# Preferences are now the strength-carrying shape from agent.prefs_model:
#   {"role_family": {"values": ["ml_engineering"], "strength": "hard"}}
StructuredPrefs = dict


class Job(TypedDict, total=False):
    source: Literal["greenhouse", "ashby"]
    company: str
    external_id: str
    title: str
    location_city: str | None
    url: str
    description: str
    role_family: str
    seniority: str
    work_mode: str
    employment_type: str
    skill_tags: list[str]
    industry: str
    facets: dict


class RankedJob(Job, total=False):
    score: float
    match_record: dict
    reason_facets: list[str]


class AgentState(TypedDict, total=False):
    user_id: str
    user_name: str | None
    resume_text: str
    experience: dict
    prefs: StructuredPrefs
    served_keys: list[str]
    new_message: str

    intent: str
    job_ref: int | None
    pending_offer: str | None
    clarify_count: int

    # Hard-preference fields already offered for relaxation, plus the
    # fingerprint of the hard prefs they were offered under. Prevents
    # re-arming `pending_offer` for a field the user already declined —
    # see graph.py's search_node. Reset (implicitly, via the fingerprint
    # mismatch) whenever the hard preferences actually change.
    offered_relaxations: list[str]
    offered_relaxations_for: str | None

    # The resume-derived proposal already put to the user, serialized. Nothing
    # else clears `_proposals()` — it stays non-empty for as long as the resume
    # suggests a role the user hasn't stated — so without this latch the same
    # question fires on 2 of every 3 turns forever (the clarify cap is the only
    # thing that ever lets a search through). Keyed by the proposal itself, so
    # a new resume that suggests something different asks again.
    proposals_offered: str | None

    results: list[RankedJob]
    shown: list[RankedJob]
    clarify_question: str | None
