from lewis_api.agent.clarify import CLARIFY_TEXT, clarify_reason, stream_clarify_reply


class FakeLLM:
    def __init__(self, chunks):
        self.chunks = chunks
        self.last_user = None

    async def stream(self, system, user):
        self.last_user = user
        for chunk in self.chunks:
            yield chunk


def test_relaxation_wins_over_every_other_reason():
    reason, detail = clarify_reason(
        {},
        proposals={"role_family": {"values": ["x"], "strength": "soft"}},
        thin_results_for="locations",
    )
    assert reason == "relaxation"
    assert detail == "locations"


def test_resume_proposals_come_next():
    reason, detail = clarify_reason(
        {},
        proposals={"role_family": {"values": ["ml_engineering"], "strength": "soft"}},
        thin_results_for=None,
    )
    assert reason == "resume_proposal"
    assert "ml_engineering" in detail


def test_missing_gating_field_is_reported():
    reason, detail = clarify_reason({}, proposals={}, thin_results_for=None)
    assert reason == "missing_field"
    assert "role" in detail


def test_ambiguous_strength_is_reported_when_nothing_is_missing():
    prefs = {
        "role_family": {"values": ["ml_engineering"], "strength": "soft"},
        "locations": {"values": ["SF"], "strength": "soft"},
        "work_mode": {"values": ["remote"], "strength": "soft"},
        "seniority": {"values": ["senior"], "strength": "soft"},
    }
    reason, _detail = clarify_reason(prefs, proposals={}, thin_results_for=None)
    assert reason == "ambiguous_strength"


def test_missing_gating_field_beats_ambiguous_strength():
    # locations is missing (gating) while work_mode is soft — missing_field
    # must win even though a soft-only field also exists.
    prefs = {
        "role_family": {"values": ["ml_engineering"], "strength": "hard"},
        "work_mode": {"values": ["remote"], "strength": "soft"},
    }
    reason, detail = clarify_reason(prefs, proposals={}, thin_results_for=None)
    assert reason == "missing_field"
    assert "location or remote work" in detail


def test_final_fallback_is_seniority_when_everything_else_is_settled():
    # Both gating fields present and hard, no field anywhere is soft —
    # nothing left to ask about except seniority.
    prefs = {
        "role_family": {"values": ["ml_engineering"], "strength": "hard"},
        "locations": {"values": ["SF"], "strength": "hard"},
    }
    reason, detail = clarify_reason(prefs, proposals={}, thin_results_for=None)
    assert reason == "missing_field"
    assert detail == "seniority level"


async def test_stream_passes_the_reason_into_the_prompt():
    llm = FakeLLM(["Which ", "cities?"])
    chunks = [
        c async for c in stream_clarify_reply("hi", {}, "missing_field", "role", llm)
    ]
    assert "".join(chunks) == "Which cities?"
    assert "missing_field" in llm.last_user
    assert "role" in llm.last_user


def test_fallback_text_is_still_available():
    assert "seniority" in CLARIFY_TEXT
