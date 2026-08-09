from lewis_api.agent.normalize import job_key


def posting_to_row(job: dict, company_id) -> dict:
    """Map a board posting (agent.state.Job shape) onto a `jobs` row.

    Facet columns are left unset — tagging is a separate pass.
    """
    return {
        "company_id": company_id,
        "source": job["source"],
        "external_id": job["external_id"],
        "url": job_key(job),
        "title": job.get("title", ""),
        "location_raw": job.get("location"),
        "description": (job.get("description") or "")[:4000],
        "posted_at": job.get("posted_at"),
        "compensation_raw": job.get("compensation"),
    }
