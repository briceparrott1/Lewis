import asyncio
import logging
import time
from collections.abc import AsyncIterator
from typing import Protocol

from anthropic import AsyncAnthropic

from lewis_api.agent.tracing import observe_generation
from lewis_api.config import get_settings

logger = logging.getLogger(__name__)


class LLM(Protocol):
    async def structured(
        self, system: str, user: str, tool_name: str, schema: dict
    ) -> dict: ...

    async def structured_batch(
        self,
        requests: list[tuple[str, str, str]],
        tool_name: str,
        schema: dict,
        *,
        poll_seconds: int = 30,
        timeout_seconds: int = 86_400,
    ) -> dict[str, dict]: ...

    def stream(self, system: str, user: str) -> AsyncIterator[str]: ...


def _usage_details(resp) -> dict | None:
    usage = getattr(resp, "usage", None)
    if usage is None:
        return None
    return {"input": usage.input_tokens, "output": usage.output_tokens}


class AnthropicLLM:
    def __init__(self, client: AsyncAnthropic | None = None, model: str | None = None):
        settings = get_settings()
        self._client = client or AsyncAnthropic(api_key=settings.anthropic_api_key)
        self._model = model or settings.agent_model

    async def structured(
        self, system: str, user: str, tool_name: str, schema: dict
    ) -> dict:
        with observe_generation(
            tool_name, self._model, {"system": system, "user": user}
        ) as generation:
            resp = await self._client.messages.create(
                model=self._model,
                # Ranking ~50 jobs needs well over 1500 output tokens; a low cap
                # truncates the tool call and yields empty results. Billing is on
                # actual output, so a high ceiling is free insurance.
                max_tokens=8192,
                system=system,
                messages=[{"role": "user", "content": user}],
                tools=[
                    {
                        "name": tool_name,
                        "description": tool_name,
                        "input_schema": schema,
                    }
                ],
                tool_choice={"type": "tool", "name": tool_name},
            )
            result = {}
            for block in resp.content:
                if block.type == "tool_use":
                    result = dict(block.input)
                    break
            generation.update(output=result, usage_details=_usage_details(resp))
            return result

    async def structured_batch(
        self,
        requests: list[tuple[str, str, str]],
        tool_name: str,
        schema: dict,
        *,
        poll_seconds: int = 30,
        timeout_seconds: int = 86_400,
    ) -> dict[str, dict]:
        """Run many structured calls through the Batches API at half price.

        `requests` is (custom_id, system, user). The return maps custom_id to
        the tool input for SUCCEEDED results only — a missing key means that
        request errored, expired, or was canceled, and the caller should leave
        those rows alone to retry on the next run.

        Failure modes: a batch that never reaches `ended` before
        `timeout_seconds` raises `TimeoutError` rather than returning partial
        results. A failure during polling or result collection (as opposed to
        submission) happens *after* the batch has already been submitted and
        billed — the caller cannot tell from the exception alone which stage
        failed.

        Not traced through `observe_generation`: that helper models one
        request/response pair, and a batch is neither. Per-request usage is
        logged instead.
        """
        if not requests:
            return {}

        batch = await self._client.messages.batches.create(
            requests=[
                {
                    "custom_id": custom_id,
                    "params": {
                        "model": self._model,
                        "max_tokens": 8192,
                        "system": system,
                        "messages": [{"role": "user", "content": user}],
                        "tools": [
                            {
                                "name": tool_name,
                                "description": tool_name,
                                "input_schema": schema,
                            }
                        ],
                        "tool_choice": {"type": "tool", "name": tool_name},
                    },
                }
                for custom_id, system, user in requests
            ]
        )
        logger.info("submitted batch %s (%d requests)", batch.id, len(requests))

        deadline = time.monotonic() + timeout_seconds
        while True:
            current = await self._client.messages.batches.retrieve(batch.id)
            if current.processing_status == "ended":
                break
            if time.monotonic() >= deadline:
                raise TimeoutError(
                    f"batch {batch.id} still {current.processing_status} after "
                    f"{timeout_seconds}s"
                )
            await asyncio.sleep(poll_seconds)

        out: dict[str, dict] = {}
        input_tokens = output_tokens = 0
        # `AsyncBatches.results` is itself a coroutine — it must be awaited to
        # get the AsyncJSONLDecoder before iterating. Async-iterating the call
        # directly type-checks against a naive fake and fails against the real
        # client, so the test double below awaits too.
        results = await self._client.messages.batches.results(batch.id)
        async for result in results:
            if result.result.type != "succeeded":
                logger.warning(
                    "batch request %s: %s", result.custom_id, result.result.type
                )
                continue
            message = result.result.message
            usage = getattr(message, "usage", None)
            if usage is not None:
                input_tokens += usage.input_tokens
                output_tokens += usage.output_tokens
            for block in message.content:
                if block.type == "tool_use":
                    out[result.custom_id] = dict(block.input)
                    break

        logger.info(
            "batch %s: %d/%d succeeded (%d in / %d out tokens)",
            batch.id,
            len(out),
            len(requests),
            input_tokens,
            output_tokens,
        )
        return out

    async def stream(self, system: str, user: str) -> AsyncIterator[str]:
        with observe_generation(
            "stream", self._model, {"system": system, "user": user}
        ) as generation:
            full_text = ""
            async with self._client.messages.stream(
                model=self._model,
                max_tokens=1024,
                system=system,
                messages=[{"role": "user", "content": user}],
            ) as stream:
                async for chunk in stream.text_stream:
                    full_text += chunk
                    yield chunk
                final = await stream.get_final_message()
            generation.update(output=full_text, usage_details=_usage_details(final))
