from scripts.seed_jobs import _NoopLLM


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
