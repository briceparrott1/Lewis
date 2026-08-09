# tests/agent/test_classify.py
from lewis_api.agent.classify import INTENTS, classify


class FakeLLM:
    def __init__(self, payload):
        self.payload = payload

    async def structured(self, system, user, tool_name, schema):
        return self.payload


async def test_returns_intent_and_extracted_prefs():
    llm = FakeLLM(
        {
            "intent": "state_preferences",
            "prefs_stated": {
                "role_family": {"values": ["ml_engineering"], "strength": "hard"}
            },
            "prefs_retracted": [],
        }
    )
    out = await classify("I want ML roles, must be ML", {}, llm)
    assert out["intent"] == "state_preferences"
    assert out["prefs_stated"]["role_family"]["values"] == ["ml_engineering"]
    assert out["job_ref"] is None


async def test_unknown_intent_falls_back_to_state_preferences():
    llm = FakeLLM({"intent": "book_me_a_flight"})
    out = await classify("hello", {}, llm)
    assert out["intent"] == "state_preferences"


async def test_out_of_vocabulary_pref_fields_are_dropped():
    llm = FakeLLM(
        {
            "intent": "state_preferences",
            "prefs_stated": {
                "role_family": {"values": ["ml_engineering"], "strength": "hard"},
                "astrological_sign": {"values": ["leo"], "strength": "hard"},
            },
        }
    )
    out = await classify("...", {}, llm)
    assert "astrological_sign" not in out["prefs_stated"]


async def test_job_ref_survives_for_job_scoped_intents():
    llm = FakeLLM({"intent": "ask_about_job", "job_ref": 3})
    out = await classify("tell me about the third one", {}, llm)
    assert out["intent"] == "ask_about_job"
    assert out["job_ref"] == 3


async def test_all_intents_are_representable():
    for intent in INTENTS:
        out = await classify("x", {}, FakeLLM({"intent": intent}))
        assert out["intent"] == intent


async def test_non_dict_prefs_stated_does_not_crash():
    llm = FakeLLM({"intent": "state_preferences", "prefs_stated": "not a dict"})
    out = await classify("x", {}, llm)
    assert out["prefs_stated"] == {}


async def test_non_list_values_on_enum_backed_field_does_not_crash():
    llm = FakeLLM(
        {
            "intent": "state_preferences",
            "prefs_stated": {
                "role_family": {"values": 42, "strength": "hard"},
            },
        }
    )
    out = await classify("x", {}, llm)
    assert "role_family" not in out["prefs_stated"]


async def test_non_list_values_on_locations_does_not_crash():
    llm = FakeLLM(
        {
            "intent": "state_preferences",
            "prefs_stated": {
                "locations": {"values": "New York", "strength": "soft"},
            },
        }
    )
    out = await classify("x", {}, llm)
    assert "locations" not in out["prefs_stated"]


async def test_partial_values_keeps_valid_and_drops_field_if_none_survive():
    llm = FakeLLM(
        {
            "intent": "state_preferences",
            "prefs_stated": {
                "role_family": {
                    "values": ["ml_engineering", "astrology"],
                    "strength": "hard",
                },
                "industry": {"values": ["not_a_real_industry"], "strength": "soft"},
            },
        }
    )
    out = await classify("x", {}, llm)
    assert out["prefs_stated"]["role_family"]["values"] == ["ml_engineering"]
    assert "industry" not in out["prefs_stated"]
