import pytest

from lewis_api.agent.classify import INTENTS
from lewis_api.agent.routing import (
    MAX_CONSECUTIVE_CLARIFIES,
    route,
)

FULL = {
    "role_family": {"values": ["ml_engineering"], "strength": "hard"},
    "locations": {"values": ["San Francisco"], "strength": "soft"},
    "work_mode": {"values": ["remote"], "strength": "soft"},
}


def _route(intent, prefs=None, **kw):
    kw.setdefault("pending_offer", None)
    kw.setdefault("clarify_count", 0)
    kw.setdefault("has_proposals", False)
    return route(intent, prefs if prefs is not None else FULL, **kw)


def test_out_of_scope_and_smalltalk_go_to_converse():
    assert _route("out_of_scope") == "converse"
    assert _route("smalltalk") == "converse"


def test_job_scoped_intents_route_to_their_nodes():
    assert _route("ask_about_job") == "explain"
    assert _route("refine_from_example") == "refine"


def test_complete_preferences_go_straight_to_search():
    assert _route("state_preferences") == "search"
    assert _route("request_jobs") == "search"


def test_thin_preferences_go_to_clarify():
    assert _route("state_preferences", prefs={}) == "clarify"


def test_resume_proposals_trigger_clarify_even_when_complete():
    assert _route("state_preferences", has_proposals=True) == "clarify"


def test_a_pending_relaxation_offer_routes_to_search():
    assert _route("state_preferences", prefs={}, pending_offer="locations") == "search"


def test_clarify_gives_up_after_the_cap_and_searches_anyway():
    assert (
        _route("state_preferences", prefs={}, clarify_count=MAX_CONSECUTIVE_CLARIFIES)
        == "search"
    )


@pytest.mark.parametrize("intent", INTENTS)
def test_every_intent_produces_a_valid_branch(intent):
    assert _route(intent) in {"clarify", "refine", "search", "explain", "converse"}
