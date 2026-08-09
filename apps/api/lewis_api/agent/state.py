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

    results: list[RankedJob]
    shown: list[RankedJob]
    clarify_question: str | None
