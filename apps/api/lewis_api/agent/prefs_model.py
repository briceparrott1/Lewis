# lewis_api/agent/prefs_model.py
"""Preferences carry their own strength, per field.

`unstated` is a real third state: "the user didn't mention compensation" has
to be distinguishable from "the user doesn't care about compensation".
"""

import hashlib
import json
from typing import Literal

Strength = Literal["hard", "soft", "unstated"]

# Weight per field for the completeness score that gates clarify-vs-search.
# Role and place are what make a search meaningful at all; the rest refine it.
_WEIGHTS = {
    "role_family": 0.4,
    "locations": 0.25,
    "work_mode": 0.15,
    "seniority": 0.1,
    "skill_tags": 0.05,
    "industry": 0.05,
}

PREF_FIELDS = tuple(_WEIGHTS)


def get(prefs: dict, field: str) -> tuple[list, str]:
    entry = prefs.get(field) or {}
    if not isinstance(entry, dict):
        # Legacy rows stored a bare list per field (pre-dates the
        # strength-carrying shape). Treat anything that isn't the expected
        # {"values": [...], "strength": ...} shape as unstated rather than
        # raising, so a leftover legacy `structured_prefs` row degrades
        # gracefully instead of 500ing every caller (fingerprint,
        # completeness, merge, ...).
        return [], "unstated"
    values = entry.get("values") or []
    strength = entry.get("strength", "unstated")
    if not values:
        return [], "unstated"
    return values, strength


def merge(prior: dict, stated: dict, retracted: list[str]) -> dict:
    """Apply this turn's extraction. Stated fields replace; retracted fields clear."""
    merged = dict(prior)
    for field, entry in (stated or {}).items():
        if not (entry or {}).get("values"):
            continue
        merged[field] = {
            "values": entry["values"],
            "strength": entry.get("strength", "soft"),
        }
    for field in retracted or []:
        merged.pop(field, None)
    return merged


def fingerprint(prefs: dict) -> str:
    """Stable hash of the HARD preferences only.

    Served jobs stay excluded while this is unchanged; a hard-preference change
    makes previously-served jobs eligible again. Soft preferences don't
    exclude anything, so they must not affect the fingerprint.
    """
    hard = {
        field: sorted(get(prefs, field)[0])
        for field in sorted(prefs)
        if get(prefs, field)[1] == "hard"
    }
    blob = json.dumps(hard, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode()).hexdigest()[:32]


def completeness(prefs: dict) -> float:
    """0.0-1.0. Deterministic and tunable without touching a prompt."""
    return sum(weight for field, weight in _WEIGHTS.items() if get(prefs, field)[0])
