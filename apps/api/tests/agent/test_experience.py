from lewis_api.agent.experience import extract_experience, suggest_prefs


class FakeLLM:
    def __init__(self, payload):
        self.payload = payload

    async def structured(self, system, user, tool_name, schema):
        return self.payload


async def test_extract_keeps_only_in_vocabulary_values():
    llm = FakeLLM(
        {
            "years_total": 6,
            "skills": ["go", "postgres", "telepathy"],
            "role_families": ["backend_engineering", "wizardry"],
            "seniority": "senior",
        }
    )
    out = await extract_experience("resume text", llm)
    assert out["years_total"] == 6
    assert out["skills"] == ["go", "postgres"]
    assert out["role_families"] == ["backend_engineering"]
    assert out["seniority"] == "senior"


async def test_extract_falls_back_to_unknown_seniority():
    llm = FakeLLM({"years_total": None, "skills": [], "seniority": "wizard"})
    out = await extract_experience("resume", llm)
    assert out["seniority"] == "unknown"
    assert out["role_families"] == []


async def test_extract_coerces_non_list_skills_and_role_families():
    llm = FakeLLM({"skills": 5, "role_families": {}, "seniority": "senior"})
    out = await extract_experience("resume", llm)
    assert out["skills"] == []
    assert out["role_families"] == []


async def test_suggest_prefs_are_soft_proposals_only():
    experience = {
        "years_total": 6,
        "skills": ["go"],
        "role_families": ["backend_engineering"],
        "seniority": "senior",
    }
    proposals = suggest_prefs(experience)
    assert proposals["role_family"]["values"] == ["backend_engineering"]
    assert all(p["strength"] == "soft" for p in proposals.values())


def test_suggest_prefs_is_empty_when_experience_is_empty():
    assert suggest_prefs({}) == {}


def test_suggest_prefs_caps_role_families_and_skills():
    experience = {
        "role_families": [
            "backend_engineering",
            "frontend_engineering",
            "data_engineering",
            "devops_sre",
        ],
        "skills": ["go", "python", "rust", "java", "sql", "aws", "docker", "redis"],
        "seniority": "senior",
    }
    proposals = suggest_prefs(experience)
    assert len(proposals["role_family"]["values"]) == 2
    assert len(proposals["skill_tags"]["values"]) == 5
    assert all(p["strength"] == "soft" for p in proposals.values())
