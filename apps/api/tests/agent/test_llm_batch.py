"""`structured_batch` against a fake Anthropic batches client.

No network, no cost. The shapes mirror the SDK: `.create()` returns an object
with an `id`, `.retrieve()` reports `processing_status`, and `.results()` is an
async iterator of per-request results keyed by `custom_id`.
"""

from types import SimpleNamespace

import pytest

from lewis_api.agent.llm import AnthropicLLM

SCHEMA = {"type": "object", "properties": {"tags": {"type": "array"}}}


class _FakeResults:
    def __init__(self, results):
        self._results = results

    def __aiter__(self):
        async def gen():
            for r in self._results:
                yield r

        return gen()


class _FakeBatches:
    """Reports `in_progress` once, then `ended` — so the poll loop is exercised."""

    def __init__(self, results):
        self._results = results
        self.retrieve_calls = 0
        self.submitted = None

    async def create(self, requests):
        self.submitted = requests
        return SimpleNamespace(id="msgbatch_1")

    async def retrieve(self, batch_id):
        self.retrieve_calls += 1
        status = "in_progress" if self.retrieve_calls == 1 else "ended"
        return SimpleNamespace(id=batch_id, processing_status=status)

    async def results(self, batch_id):
        # Coroutine, matching the real AsyncBatches.results: callers await it
        # to get the async iterator. A non-async fake here would let broken
        # production code pass its tests.
        return _FakeResults(self._results)


def _succeeded(custom_id, tags):
    block = SimpleNamespace(type="tool_use", input={"tags": tags})
    message = SimpleNamespace(
        content=[block], usage=SimpleNamespace(input_tokens=10, output_tokens=5)
    )
    return SimpleNamespace(
        custom_id=custom_id,
        result=SimpleNamespace(type="succeeded", message=message),
    )


def _errored(custom_id):
    return SimpleNamespace(
        custom_id=custom_id,
        result=SimpleNamespace(type="errored", message=None),
    )


def _llm(results):
    batches = _FakeBatches(results)
    client = SimpleNamespace(messages=SimpleNamespace(batches=batches))
    llm = AnthropicLLM(client=client, model="claude-haiku-4-5-20251001")
    return llm, batches


async def test_structured_batch_returns_succeeded_results_keyed_by_custom_id():
    llm, batches = _llm([_succeeded("b-0", [{"external_id": "1"}])])
    out = await llm.structured_batch(
        [("b-0", "sys", "user")], tool_name="tag_jobs", schema=SCHEMA, poll_seconds=0
    )
    assert out == {"b-0": {"tags": [{"external_id": "1"}]}}
    # One request submitted, carrying the custom_id and forcing the tool call.
    assert len(batches.submitted) == 1
    assert batches.submitted[0]["custom_id"] == "b-0"
    assert batches.submitted[0]["params"]["tool_choice"] == {
        "type": "tool",
        "name": "tag_jobs",
    }


async def test_structured_batch_polls_until_ended():
    llm, batches = _llm([_succeeded("b-0", [])])
    await llm.structured_batch(
        [("b-0", "sys", "user")], tool_name="tag_jobs", schema=SCHEMA, poll_seconds=0
    )
    assert batches.retrieve_calls == 2


async def test_structured_batch_omits_failed_results():
    """A dropped key is how the caller learns to leave those rows stale.
    Returning a partial or empty dict for them would tag jobs with nothing."""
    llm, _ = _llm([_succeeded("b-0", [{"external_id": "1"}]), _errored("b-1")])
    out = await llm.structured_batch(
        [("b-0", "s", "u"), ("b-1", "s", "u")],
        tool_name="tag_jobs",
        schema=SCHEMA,
        poll_seconds=0,
    )
    assert set(out) == {"b-0"}


async def test_structured_batch_gives_up_after_the_timeout():
    class _NeverEnds(_FakeBatches):
        async def retrieve(self, batch_id):
            self.retrieve_calls += 1
            return SimpleNamespace(id=batch_id, processing_status="in_progress")

    batches = _NeverEnds([])
    client = SimpleNamespace(messages=SimpleNamespace(batches=batches))
    llm = AnthropicLLM(client=client, model="claude-haiku-4-5-20251001")
    with pytest.raises(TimeoutError):
        await llm.structured_batch(
            [("b-0", "s", "u")],
            tool_name="tag_jobs",
            schema=SCHEMA,
            poll_seconds=0,
            timeout_seconds=0,
        )
