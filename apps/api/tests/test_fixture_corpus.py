from lewis_api.agent import taxonomy


def test_fixture_corpus_is_non_trivial(fixture_jobs):
    assert len(fixture_jobs) >= 20
    assert len({j["role_family"] for j in fixture_jobs}) >= 3


def test_every_fixture_tag_is_in_the_taxonomy(fixture_jobs):
    for job in fixture_jobs:
        assert job["role_family"] in taxonomy.ROLE_FAMILIES, job["url"]
        assert job["seniority"] in taxonomy.SENIORITY, job["url"]
        assert job["work_mode"] in taxonomy.WORK_MODES, job["url"]
        assert job["employment_type"] in taxonomy.EMPLOYMENT_TYPES, job["url"]
        for skill in job["skill_tags"]:
            assert skill in taxonomy.SKILLS, f"{job['url']}: {skill}"


def test_fixture_corpus_matches_the_current_taxonomy_version(fixture_jobs):
    for job in fixture_jobs:
        assert job["taxonomy_version"] == taxonomy.TAXONOMY_VERSION
