from scripts.seed_jobs import _NoopLLM, main


async def test_noop_llm_satisfies_structured_batch():
    """`tag_untagged` (called by `--dry-run`, the first command in the ops
    runbook) calls `llm.structured_batch` exclusively. `_NoopLLM` used to
    implement only `structured`, so a dry run with pending jobs hit an
    AttributeError that the batch-submission handler swallowed, reporting
    every pending job as failed instead of what it really was: nothing was
    wrong, tagging was just skipped."""
    llm = _NoopLLM()
    requests = [("batch-0", "system", "user")]
    assert await llm.structured_batch(requests, tool_name="tag_jobs", schema={}) == {}


class _FakeSessionCtx:
    async def __aenter__(self):
        return None

    async def __aexit__(self, *exc_info):
        return False


async def test_dry_run_reports_zero_tagged_and_zero_failed(monkeypatch):
    """`--dry-run` used to pass `max_tag=None` through to `ingest_boards`, so
    `tag_untagged` matched every pending row and then counted every one as
    failed against `_NoopLLM`'s empty result — a healthy dry run printed
    `jobs_tag_failed=<every pending job>`. `max_tag=0` on a dry run must make
    `tag_untagged` short-circuit before it ever calls the LLM, so the report
    reads (tagged, failed) == (0, 0) regardless of how many jobs are pending."""
    monkeypatch.setattr("scripts.seed_jobs.load_seed", list)
    captured = {}

    async def fake_ingest_boards(session, entries, fetch_one, llm, *, max_tag):
        from lewis_api.ingest.pipeline import IngestReport

        captured["max_tag"] = max_tag
        return IngestReport(jobs_tagged=0, jobs_tag_failed=0)

    monkeypatch.setattr("scripts.seed_jobs.ingest_boards", fake_ingest_boards)
    monkeypatch.setattr(
        "scripts.seed_jobs.async_session_maker", lambda: _FakeSessionCtx()
    )

    await main(boards=0, dry_run=True, max_tag=None)

    assert captured["max_tag"] == 0
