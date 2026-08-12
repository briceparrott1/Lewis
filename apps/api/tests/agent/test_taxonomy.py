# tests/agent/test_taxonomy.py
from lewis_api.agent import taxonomy


def test_version_is_a_positive_int():
    assert isinstance(taxonomy.TAXONOMY_VERSION, int)
    assert taxonomy.TAXONOMY_VERSION >= 1


def test_vocabularies_are_non_empty_and_lowercase_snake():
    for name in ("ROLE_FAMILIES", "SKILLS", "WORK_MODES", "EMPLOYMENT_TYPES"):
        values = getattr(taxonomy, name)
        assert values, f"{name} is empty"
        for v in values:
            assert v == v.lower().replace(" ", "_"), f"{name} has {v!r}"


def test_seniority_matches_existing_ladder_plus_unknown():
    from lewis_api.agent.seniority import LADDER

    assert taxonomy.SENIORITY == frozenset(LADDER) | {"unknown"}


def test_unknown_is_available_on_every_enum_facet():
    for name in ("ROLE_FAMILIES", "WORK_MODES", "EMPLOYMENT_TYPES", "INDUSTRIES"):
        assert "unknown" in getattr(taxonomy, name), name


def test_job_facet_schema_constrains_role_family_to_the_enum():
    schema = taxonomy.job_facet_schema()
    props = schema["properties"]
    assert set(props["role_family"]["enum"]) == set(taxonomy.ROLE_FAMILIES)
    assert set(props["skill_tags"]["items"]["enum"]) == set(taxonomy.SKILLS)
    assert "external_id" in schema["required"]


def test_location_format_is_shared_by_both_extractors():
    """The tagger and the classifier must state the same location rule.

    `locations` is the one facet with no shared vocabulary, so a case-folded
    string comparison is only safe if both sides were told to emit the same
    format. Importing one constant is what stops them drifting.
    """
    from lewis_api.agent import classify
    from lewis_api.ingest import tagger

    assert taxonomy.LOCATION_FORMAT in tagger._SYSTEM
    assert taxonomy.LOCATION_FORMAT in classify._SYSTEM
    # Pin the specific ambiguities that bit us: the fixture contained region
    # as both 'CA' and 'California'.
    assert "New York" in taxonomy.LOCATION_FORMAT
    assert "California" in taxonomy.LOCATION_FORMAT
    assert "United States" in taxonomy.LOCATION_FORMAT
