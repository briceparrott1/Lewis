"""Projects the resume into the shared taxonomy — once, at upload.

The resume is EVIDENCE, not preference. It participates in scoring and it may
*propose* preferences through clarify, but it never filters and it is never
merged into structured_prefs without the user confirming.
"""

from lewis_api.agent import taxonomy

_SYSTEM = (
    "Extract structured experience from this resume using ONLY the allowed "
    "values in the schema. years_total: total years of professional experience. "
    "role_families: the families the person has actually worked in. seniority: "
    "their current level. Use 'unknown' rather than guessing."
)


def _schema() -> dict:
    return {
        "type": "object",
        "properties": {
            "years_total": {"type": ["integer", "null"]},
            "skills": {
                "type": "array",
                "items": {"type": "string", "enum": sorted(taxonomy.SKILLS)},
            },
            "role_families": {
                "type": "array",
                "items": {"type": "string", "enum": sorted(taxonomy.ROLE_FAMILIES)},
            },
            "seniority": {"type": "string", "enum": sorted(taxonomy.SENIORITY)},
        },
        "required": ["skills", "role_families", "seniority"],
    }


async def extract_experience(resume_text: str, llm) -> dict:
    raw = await llm.structured(
        system=_SYSTEM,
        user=f"Resume:\n{resume_text[:6000]}",
        tool_name="extract_experience",
        schema=_schema(),
    )
    seniority = raw.get("seniority")
    skills = raw.get("skills")
    if not isinstance(skills, list):
        skills = []
    role_families = raw.get("role_families")
    if not isinstance(role_families, list):
        role_families = []
    return {
        "years_total": raw.get("years_total"),
        "skills": [s for s in skills if s in taxonomy.SKILLS],
        "role_families": [r for r in role_families if r in taxonomy.ROLE_FAMILIES],
        "seniority": seniority if seniority in taxonomy.SENIORITY else "unknown",
    }


def suggest_prefs(experience: dict) -> dict:
    """Preference PROPOSALS derived from the resume, for clarify to confirm.

    Never merge these directly — a career changer's resume would otherwise
    fight the direction they actually want.
    """
    proposals: dict = {}
    families = experience.get("role_families") or []
    if families:
        proposals["role_family"] = {"values": families[:2], "strength": "soft"}
    skills = experience.get("skills") or []
    if skills:
        proposals["skill_tags"] = {"values": skills[:5], "strength": "soft"}
    seniority = experience.get("seniority")
    if seniority and seniority != "unknown":
        proposals["seniority"] = {"values": [seniority], "strength": "soft"}
    return proposals
