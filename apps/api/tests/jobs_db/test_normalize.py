import logging

from lewis_api.jobs_db.normalize import DESCRIPTION_CAP, posting_to_row


def _posting(description: str) -> dict:
    return {
        "source": "greenhouse",
        "external_id": "1",
        "url": "https://boards.greenhouse.io/acme/jobs/1",
        "title": "Staff Engineer",
        "location": "San Francisco, CA",
        "description": description,
    }


def test_description_cap_is_8000():
    assert DESCRIPTION_CAP == 8000


def test_a_short_description_is_stored_whole():
    row = posting_to_row(_posting("A" * 5000), company_id=None)
    assert len(row["description"]) == 5000


def test_an_overlong_description_is_capped_and_logged(caplog):
    """Truncation must be visible. A silently clipped posting looks exactly
    like a short one, and the fields the tagger needs (comp, visa, years) sit
    at the end."""
    with caplog.at_level(logging.WARNING, logger="lewis_api.jobs_db.normalize"):
        row = posting_to_row(_posting("A" * 9000), company_id=None)
    assert len(row["description"]) == DESCRIPTION_CAP
    assert "truncated" in caplog.text
    assert "https://boards.greenhouse.io/acme/jobs/1" in caplog.text
