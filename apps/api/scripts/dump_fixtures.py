"""Freeze a slice of the real tagged corpus as the golden-test fixture.

Fixtures must come from the real tagger, not from imagination — hand-authored
tags drift from what the tagger actually emits.

    uv run python scripts/dump_fixtures.py
"""

import asyncio
import json
from collections import defaultdict
from pathlib import Path

from sqlalchemy import select

from lewis_api.db.base import async_session_maker
from lewis_api.db.models import Company, Job

OUT = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "tagged_jobs.json"

FIELDS = (
    "external_id",
    "url",
    "title",
    "role_family",
    "seniority",
    "work_mode",
    "employment_type",
    "location_city",
    "location_region",
    "location_country",
    "skill_tags",
    "facets",
    "taxonomy_version",
)

TARGET = 60
# A board's job URLs all share one prefix, so ordering by URL alone clusters
# every row into a single company. Capping per company keeps the fixture
# company-diverse, which the matcher's COMPANY_CAP diversity test depends on.
PER_COMPANY_CAP = 3


async def main() -> None:
    async with async_session_maker() as session:
        rows = (
            await session.execute(
                select(Job, Company.name, Company.industry)
                .join(Company, Job.company_id == Company.id)
                .where(Job.taxonomy_version.isnot(None))
                .order_by(Company.name, Job.url)
            )
        ).all()

    per_company_count: dict[str, int] = defaultdict(int)
    selected = []
    for job, name, industry in rows:
        if per_company_count[name] >= PER_COMPANY_CAP:
            continue
        per_company_count[name] += 1
        selected.append((job, name, industry))
        if len(selected) == TARGET:
            break

    payload = [
        {**{f: getattr(job, f) for f in FIELDS}, "company": name, "industry": industry}
        for job, name, industry in selected
    ]
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n")
    print(f"wrote {len(payload)} jobs to {OUT}")
    print(f"distinct companies: {len(per_company_count)}")
    print(f"distinct role families: {len({j['role_family'] for j in payload})}")
    print(f"distinct seniorities: {len({j['seniority'] for j in payload})}")
    print(f"distinct work modes: {len({j['work_mode'] for j in payload})}")


if __name__ == "__main__":
    asyncio.run(main())
