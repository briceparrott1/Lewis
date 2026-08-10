# tests/agent/test_prefs_model.py
from lewis_api.agent import prefs_model as pm


def test_get_returns_values_and_strength_with_unstated_default():
    prefs = {"role_family": {"values": ["ml_engineering"], "strength": "hard"}}
    assert pm.get(prefs, "role_family") == (["ml_engineering"], "hard")
    assert pm.get(prefs, "locations") == ([], "unstated")


def test_get_treats_empty_values_as_unstated_regardless_of_strength():
    prefs = {"locations": {"values": [], "strength": "hard"}}
    assert pm.get(prefs, "locations") == ([], "unstated")


def test_get_degrades_a_legacy_bare_list_entry_to_unstated():
    """Rows written before the strength-carrying shape stored a bare list per
    field (e.g. {"locations": ["SF"]}). `get` must not raise on these."""
    legacy = {"role_keywords": ["fde"], "locations": ["SF"], "seniority": "senior"}
    assert pm.get(legacy, "locations") == ([], "unstated")
    assert pm.get(legacy, "seniority") == ([], "unstated")
    assert pm.get(legacy, "role_keywords") == ([], "unstated")


def test_fingerprint_and_completeness_tolerate_a_legacy_flat_prefs_dict():
    legacy = {"role_keywords": ["fde"], "locations": ["SF"], "seniority": "senior"}
    assert pm.fingerprint(legacy) == pm.fingerprint({})
    assert pm.completeness(legacy) == 0.0


def test_merge_adds_new_fields():
    merged = pm.merge({}, {"locations": {"values": ["NYC"], "strength": "soft"}}, [])
    assert pm.get(merged, "locations") == (["NYC"], "soft")


def test_merge_replaces_rather_than_accumulating():
    prior = {"locations": {"values": ["NYC"], "strength": "soft"}}
    merged = pm.merge(prior, {"locations": {"values": ["SF"], "strength": "soft"}}, [])
    assert pm.get(merged, "locations")[0] == ["SF"]


def test_merge_retracts_a_field_entirely():
    prior = {"locations": {"values": ["NYC"], "strength": "hard"}}
    merged = pm.merge(prior, {}, ["locations"])
    assert pm.get(merged, "locations") == ([], "unstated")


def test_fingerprint_ignores_soft_and_unstated_changes():
    hard = {"role_family": {"values": ["ml_engineering"], "strength": "hard"}}
    a = {**hard, "locations": {"values": ["NYC"], "strength": "soft"}}
    b = {**hard, "locations": {"values": ["SF"], "strength": "soft"}}
    assert pm.fingerprint(a) == pm.fingerprint(b)


def test_fingerprint_changes_when_a_hard_preference_changes():
    a = {"locations": {"values": ["NYC"], "strength": "hard"}}
    b = {"locations": {"values": ["SF"], "strength": "hard"}}
    assert pm.fingerprint(a) != pm.fingerprint(b)


def test_fingerprint_changes_when_strength_flips_with_same_values():
    a = {"locations": {"values": ["NYC"], "strength": "soft"}}
    b = {"locations": {"values": ["NYC"], "strength": "hard"}}
    assert pm.fingerprint(a) != pm.fingerprint(b)


def test_fingerprint_is_order_insensitive_within_a_field():
    a = {"locations": {"values": ["NYC", "SF"], "strength": "hard"}}
    b = {"locations": {"values": ["SF", "NYC"], "strength": "hard"}}
    assert pm.fingerprint(a) == pm.fingerprint(b)


def test_completeness_rises_as_gating_fields_are_filled():
    empty = pm.completeness({})
    role_only = pm.completeness(
        {"role_family": {"values": ["ml_engineering"], "strength": "hard"}}
    )
    role_and_place = pm.completeness(
        {
            "role_family": {"values": ["ml_engineering"], "strength": "hard"},
            "locations": {"values": ["SF"], "strength": "soft"},
        }
    )
    assert empty < role_only < role_and_place
