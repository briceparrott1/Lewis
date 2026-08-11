import logging

from lewis_api.agent.normalize import job_key

logger = logging.getLogger(__name__)

# Capped here once on the way into the row so one pathological posting can't
# blow up both a DB row and a batch's token budget: 8,000 chars is roughly
# 2,000 tokens, so a 20-job batch stays near 40K against Haiku 4.5's 200K window.
# Descriptions are the tagger's only source for compensation, visa status, and
# years-of-experience on Greenhouse boards, which don't expose them as fields.
DESCRIPTION_CAP = 8000


def posting_to_row(job: dict, company_id) -> dict:
    """Map a board posting (agent.state.Job shape) onto a `jobs` row.

    Facet columns are left unset — tagging is a separate pass.
    """
    description = job.get("description") or ""
    if len(description) > DESCRIPTION_CAP:
        logger.warning(
            "description truncated to %d chars (was %d): %s",
            DESCRIPTION_CAP,
            len(description),
            job_key(job),
        )
        description = description[:DESCRIPTION_CAP]
    return {
        "company_id": company_id,
        "source": job["source"],
        "external_id": job["external_id"],
        "url": job_key(job),
        "title": job.get("title", ""),
        "location_raw": job.get("location"),
        "description": description,
        "posted_at": job.get("posted_at"),
        "compensation_raw": job.get("compensation"),
    }
