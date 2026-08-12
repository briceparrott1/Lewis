"""One-off corpus seed. Run once — this spends real API budget.

uv run python scripts/seed_jobs.py --boards 252
uv run python scripts/seed_jobs.py --dry-run                    # fetch + upsert, no tagging
uv run python scripts/seed_jobs.py --boards 0 --max-tag 200     # tag a sample, then stop
"""

import argparse
import asyncio
import logging

import httpx

from lewis_api.agent.llm import AnthropicLLM
from lewis_api.agent.sources.ashby import fetch_ashby
from lewis_api.agent.sources.greenhouse import fetch_greenhouse
from lewis_api.agent.sources.seed import load_seed
from lewis_api.db.base import async_session_maker
from lewis_api.ingest.pipeline import ingest_boards

logging.basicConfig(level=logging.INFO)


class _NoopLLM:
    async def structured_batch(self, requests, tool_name, schema, **kw):
        return {}


async def main(boards: int, dry_run: bool, max_tag: int | None) -> None:
    entries = load_seed()[:boards]
    failed_tokens: list[str] = []

    async with httpx.AsyncClient(timeout=10) as client:

        async def fetch_one(entry):
            fetcher = fetch_greenhouse if entry.source == "greenhouse" else fetch_ashby
            try:
                return await fetcher(entry.board_token, client)
            except Exception:
                # ingest_boards counts this as boards_failed and swallows the
                # exception itself — capture the token here so a bad fetcher
                # (raising on every board) is loud instead of looking like a
                # plausible partial-failure report.
                failed_tokens.append(entry.board_token)
                raise

        llm = _NoopLLM() if dry_run else AnthropicLLM()
        async with async_session_maker() as session:
            report = await ingest_boards(
                session,
                entries,
                fetch_one,
                llm,
                # _NoopLLM.structured_batch returns {}, so on a dry run
                # tag_untagged would see every pending job as missing from
                # the result and count it as failed. limit=0 short-circuits
                # tag_untagged before it calls the LLM at all, giving a
                # clean (0, 0) instead of a false "everything failed".
                max_tag=0 if dry_run else max_tag,
            )

    print(report)

    # `report.boards_failed` alone reads the same whether one flaky board
    # failed or every fetcher call raised — make the difference impossible
    # to miss. Likewise, boards that fetch fine but yield nothing (bad
    # token, empty board) look identical to a healthy run unless flagged.
    if report.boards_failed:
        total = report.boards_ok + report.boards_failed
        print(f"\n*** {report.boards_failed}/{total} BOARDS FAILED TO FETCH ***")
        print("Failed board tokens:", ", ".join(failed_tokens))
        if report.boards_ok == 0:
            print(
                "!!! EVERY BOARD FAILED — this is almost certainly a broken "
                "fetcher, not 90 dead boards. Do not trust jobs_upserted "
                "above; investigate before re-running (re-running the real "
                "seed spends budget again). !!!"
            )
    if report.boards_ok and report.jobs_upserted == 0:
        print(
            "\n*** boards responded OK but zero jobs were upserted — "
            "boards had nothing, not a fetch failure. Check board tokens "
            "or response parsing. ***"
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--boards", type=int, default=90)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument(
        "--max-tag",
        type=int,
        default=None,
        help="Cap how many jobs this run tags. Tagging costs real money; use "
        "this to tag a sample and check its quality before committing the "
        "rest of the budget.",
    )
    args = parser.parse_args()
    asyncio.run(main(args.boards, args.dry_run, args.max_tag))
