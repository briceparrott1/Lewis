# tests/agent/test_classify.py
import logging

from lewis_api.agent import prefs_model, taxonomy
from lewis_api.agent.classify import INTENTS, _clean_stated, _schema, classify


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


def test_schema_constrains_enum_backed_fields_to_taxonomy():
    props = _schema()["properties"]["prefs_stated"]["properties"]
    enum_fields = {
        "role_family": taxonomy.ROLE_FAMILIES,
        "work_mode": taxonomy.WORK_MODES,
        "seniority": taxonomy.SENIORITY,
        "skill_tags": taxonomy.SKILLS,
        "industry": taxonomy.INDUSTRIES,
    }
    for field, vocab in enum_fields.items():
        items = props[field]["properties"]["values"]["items"]
        assert items == {"type": "string", "enum": sorted(vocab)}

    # locations is deliberately free text — no enum constraint.
    location_items = props["locations"]["properties"]["values"]["items"]
    assert location_items == {"type": "string"}


def test_clean_stated_drops_non_string_elements_on_the_vocab_less_field():
    """`locations` has no vocab, so nothing else filters its elements. A
    non-string survivor reaches prefs_model.fingerprint()'s sorted() and
    raises TypeError mid-turn, uncaught."""
    out = _clean_stated(
        {"locations": {"values": ["san francisco", 5], "strength": "hard"}}
    )
    assert out["locations"]["values"] == ["san francisco"]
    prefs_model.fingerprint({**out})  # would raise before the element guard


def test_clean_stated_drops_unhashable_elements_without_raising():
    """The vocab check is a `in frozenset` test, so an unhashable element
    raised `TypeError: unhashable type` inside the guard itself."""
    stated = {
        "role_family": {
            "values": [["backend_engineering"], {"a": 1}],
            "strength": "hard",
        },
        "locations": {"values": [["nyc"]], "strength": "soft"},
    }
    assert _clean_stated(stated) == {}


def test_clean_stated_rejects_an_unrecognized_strength():
    stated = {"locations": {"values": ["nyc"], "strength": "mandatory"}}
    assert _clean_stated(stated)["locations"]["strength"] == "soft"


def test_clean_stated_drops_and_logs_human_readable_role_family(caplog):
    # The exact real-world payload from the live smoke test: the model wrote
    # the human-readable form instead of the taxonomy token.
    stated = {
        "role_family": {"values": ["backend engineering"], "strength": "hard"},
        "locations": {"values": ["San Francisco"], "strength": "hard"},
        "seniority": {"values": ["senior"], "strength": "hard"},
    }
    with caplog.at_level(logging.WARNING):
        out = _clean_stated(stated)

    assert "role_family" not in out
    assert out["locations"]["values"] == ["San Francisco"]
    assert out["seniority"]["values"] == ["senior"]
    assert any(
        "role_family" in r.getMessage() and "backend engineering" in r.getMessage()
        for r in caplog.records
    )
