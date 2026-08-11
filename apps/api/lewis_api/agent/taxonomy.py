"""The shared vocabulary every extractor must emit into.

Deterministic matching only works if both sides of a comparison live in the
same vocabulary. This module is that contract: it feeds the job tagger, the
preference parser, and the resume extractor, so none of them can produce an
out-of-vocabulary value.

Bump TAXONOMY_VERSION whenever a vocabulary changes. Re-tagging is then
`WHERE taxonomy_version < TAXONOMY_VERSION`.
"""

from lewis_api.agent.seniority import LADDER

TAXONOMY_VERSION = 1

# The one facet with no closed vocabulary on either side. `matcher.score._verdict`
# compares locations by case-folded string equality, so a "NYC" preference is a
# mismatch against a "New York City" tag — there is no alias table behind it.
# Both generators are therefore constrained at the prompt instead, from this one
# string, so the tagger and the classifier cannot drift apart.
LOCATION_FORMAT = (
    "Location format: write every place name in full English, with no "
    "abbreviations and no state or country suffix on the city. "
    'Use "New York" (not "NYC" or "New York City"), "San Francisco" (not "SF"), '
    '"California" (not "CA"), "United States" (not "US" or "USA").'
)

ROLE_FAMILIES = frozenset(
    {
        "backend_engineering",
        "frontend_engineering",
        "fullstack_engineering",
        "mobile_engineering",
        "infrastructure_engineering",
        "devops_sre",
        "security_engineering",
        "data_engineering",
        "data_science",
        "ml_engineering",
        "research_science",
        "qa_testing",
        "embedded_engineering",
        "hardware_engineering",
        "solutions_engineering",
        "engineering_management",
        "product_management",
        "product_design",
        "technical_writing",
        "data_analytics",
        "it_support",
        "sales",
        "marketing",
        "customer_success",
        "operations",
        "finance",
        "people_hr",
        "legal",
        "unknown",
    }
)

SKILLS = frozenset(
    {
        # languages
        "python",
        "javascript",
        "typescript",
        "go",
        "rust",
        "java",
        "kotlin",
        "swift",
        "ruby",
        "php",
        "c",
        "cpp",
        "csharp",
        "scala",
        "elixir",
        "sql",
        # frontend
        "react",
        "vue",
        "angular",
        "svelte",
        "nextjs",
        "css",
        "html",
        "react_native",
        "ios",
        "android",
        # backend / infra
        "node",
        "django",
        "flask",
        "fastapi",
        "rails",
        "spring",
        "dotnet",
        "graphql",
        "rest_api",
        "grpc",
        "microservices",
        "postgres",
        "mysql",
        "mongodb",
        "redis",
        "elasticsearch",
        "kafka",
        "aws",
        "gcp",
        "azure",
        "kubernetes",
        "docker",
        "terraform",
        "ci_cd",
        "linux",
        "networking",
        # data / ml
        "pytorch",
        "tensorflow",
        "pandas",
        "spark",
        "airflow",
        "dbt",
        "snowflake",
        "databricks",
        "llm",
        "nlp",
        "computer_vision",
        "recommender_systems",
        "statistics",
        "experimentation",
        # other
        "security",
        "cryptography",
        "embedded",
        "robotics",
        "distributed_systems",
        "performance_optimization",
        "accessibility",
        "figma",
        "product_analytics",
    }
)

WORK_MODES = frozenset({"onsite", "hybrid", "remote", "unknown"})

EMPLOYMENT_TYPES = frozenset(
    {"full_time", "part_time", "contract", "internship", "unknown"}
)

SENIORITY = frozenset(LADDER) | {"unknown"}

INDUSTRIES = frozenset(
    {
        "devtools",
        "fintech",
        "enterprise_saas",
        "cybersecurity",
        "ai_ml",
        "healthtech",
        "ecommerce",
        "gaming",
        "consumer",
        "hardware_robotics",
        "edtech",
        "climate_energy",
        "biotech",
        "logistics_supply_chain",
        "real_estate",
        "media_entertainment",
        "unknown",
    }
)


def job_facet_schema() -> dict:
    """JSON Schema for the tagger's structured output, one entry per job."""
    return {
        "type": "object",
        "properties": {
            "external_id": {"type": "string"},
            "role_family": {"type": "string", "enum": sorted(ROLE_FAMILIES)},
            "seniority": {"type": "string", "enum": sorted(SENIORITY)},
            "work_mode": {"type": "string", "enum": sorted(WORK_MODES)},
            "employment_type": {
                "type": "string",
                "enum": sorted(EMPLOYMENT_TYPES),
            },
            "skill_tags": {
                "type": "array",
                "items": {"type": "string", "enum": sorted(SKILLS)},
            },
            "location_city": {"type": ["string", "null"]},
            "location_region": {"type": ["string", "null"]},
            "location_country": {"type": ["string", "null"]},
            "comp_min": {"type": ["integer", "null"]},
            "comp_max": {"type": ["integer", "null"]},
            "years_min": {"type": ["integer", "null"]},
            "years_max": {"type": ["integer", "null"]},
            "visa_sponsorship": {"type": ["boolean", "null"]},
        },
        "required": [
            "external_id",
            "role_family",
            "seniority",
            "work_mode",
            "employment_type",
            "skill_tags",
            # Required, but still nullable. Optional+nullable let the model
            # drop the field silently, and 88.3% of real tagger output did
            # exactly that. An explicit null still means "the posting didn't
            # say"; it just has to be stated.
            "location_city",
            "location_region",
            "location_country",
        ],
    }
