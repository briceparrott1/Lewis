import json
import logging

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from lewis_api.agent import prefs_model
from lewis_api.agent.graph import run_agent
from lewis_api.auth.deps import get_current_user
from lewis_api.db.base import async_session_maker, get_session
from lewis_api.db.models import ServedJob, User, UserProfile
from lewis_api.schemas import ChatIn

router = APIRouter(prefix="/api", tags=["chat"])

logger = logging.getLogger(__name__)


_TURN_FAILED = (
    "Something went wrong on my end and I couldn't finish that search — "
    "try asking again?"
)


def _frame(event: dict) -> str:
    return f"event: {event['type']}\ndata: {json.dumps(event)}\n\n"


# The two post-stream writes use fresh, request-independent sessions: the
# request-scoped `session` may already be torn down by the time the stream
# finishes. They are deliberately separate transactions — they record
# unrelated state, and a failure in one must never roll back the other.
# (They shared one once, and a bad served-job row silently discarded the
# user's just-stated preference change with it.)


async def _prefs_from_checkpoint(graph, thread_id: str, fallback: dict) -> dict:
    """The turn's merged preferences, read back from the graph checkpoint.

    Only used on the failure path: recovery must never be the reason a turn
    fails, so anything unexpected here falls back to what was already stored.
    """
    try:
        snapshot = await graph.aget_state({"configurable": {"thread_id": thread_id}})
        prefs = snapshot.values.get("prefs")
    except Exception:
        logger.exception("Could not recover preferences for thread %s", thread_id)
        return fallback
    return prefs if isinstance(prefs, dict) else fallback


async def _persist_prefs(user_id, prefs: dict) -> None:
    async with async_session_maker() as session:
        try:
            profile = await session.get(UserProfile, user_id)
            if profile is None:
                session.add(UserProfile(user_id=user_id, structured_prefs=prefs))
            else:
                profile.structured_prefs = prefs
            await session.commit()
        except Exception:
            logger.exception("Failed to persist preferences for user %s", user_id)
            await session.rollback()


async def _record_served_jobs(
    user_id, keys: list[str], fingerprint: str, match_records: dict
) -> None:
    """Upsert, not insert: a job is legitimately re-served under a new
    fingerprint once a hard preference changes (that's the point of
    fingerprint scoping), which collides on the `(user_id, job_key)` primary
    key."""
    if not keys:
        return
    async with async_session_maker() as session:
        try:
            for key in keys:
                stmt = (
                    pg_insert(ServedJob)
                    .values(
                        user_id=user_id,
                        job_key=key,
                        prefs_fingerprint=fingerprint,
                        match_record=match_records.get(key, {}),
                    )
                    .on_conflict_do_update(
                        index_elements=["user_id", "job_key"],
                        set_={
                            "prefs_fingerprint": fingerprint,
                            "match_record": match_records.get(key, {}),
                            "served_at": func.now(),
                        },
                    )
                )
                await session.execute(stmt)
            await session.commit()
        except Exception:
            logger.exception("Failed to record served jobs for user %s", user_id)
            await session.rollback()


@router.post("/chat")
async def chat(
    body: ChatIn,
    request: Request,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> StreamingResponse:
    profile = await session.get(UserProfile, user.id)
    resume_text = (profile.resume_text if profile else "") or ""
    experience = (profile.experience if profile else {}) or {}
    prior_prefs = (profile.structured_prefs if profile else {}) or {}
    user_name = (profile.name if profile else None) or None
    current_fp = prefs_model.fingerprint(prior_prefs)
    # `prefs_fingerprint` is nullable and rows served before this column existed
    # are all NULL, which never equals `current_fp` (a real hash). That's a
    # deliberate, one-time consequence of this rollout, not a bug: on first
    # deploy every job served under the old (unscoped) exclusion becomes
    # eligible again exactly once, rather than being permanently hidden with
    # no fingerprint to ever match against. Backfilling those rows isn't
    # possible — the historical prefs shape that produced them didn't reliably
    # carry the hard/soft distinction `fingerprint()` depends on.
    served_rows = await session.scalars(
        select(ServedJob.job_key).where(
            ServedJob.user_id == user.id,
            ServedJob.prefs_fingerprint == current_fp,
        )
    )
    served_keys = list(served_rows)
    graph = request.app.state.agent_graph
    thread_id = f"{user.id}:{body.conversation_id}"
    user_id = user.id

    async def gen():
        newly_served: list[str] = []
        final_prefs = prior_prefs
        match_records: dict = {}
        final_fp = current_fp
        # A node raising must not take the turn's writes down with it: without
        # this, the exception escapes the generator, both write blocks below
        # are skipped (the user's just-stated preferences are lost, and they
        # must restate them), and the client gets no narrative, no clarify and
        # no done frame — so the UI shows their own message and nothing else.
        try:
            events = run_agent(
                graph,
                user_id=str(user_id),
                resume_text=resume_text,
                experience=experience,
                prior_prefs=prior_prefs,
                served_keys=served_keys,
                message=body.message,
                thread_id=thread_id,
                user_name=user_name,
            )
            async for event in events:
                if event["type"] == "done":
                    newly_served = event.get("served_keys", [])
                    match_records = event.get("match_records", {})
                    final_prefs = event.get("prefs", prior_prefs)
                    final_fp = event.get("prefs_fingerprint", current_fp)
                    if not isinstance(newly_served, list):
                        newly_served = []
                    # Filter per element, not just the container: a single
                    # malformed key (e.g. a non-string) must not void the
                    # whole turn's persistence via a DB-layer error on that
                    # one row.
                    newly_served = [k for k in newly_served if isinstance(k, str)]
                    if not isinstance(match_records, dict):
                        match_records = {}
                    if not isinstance(final_prefs, dict):
                        final_prefs = prior_prefs
                yield _frame(event)
        except Exception:
            logger.exception("Chat turn failed for user %s", user_id)
            # `run_agent` only emits `done` — the one event carrying the
            # turn's prefs — after the graph has finished, so a node that
            # raises means we never saw them. They are in the checkpoint
            # regardless: `classify_node` merged and checkpointed them before
            # the failing node ran. Read them back, or the user's just-stated
            # preferences are lost and they have to restate them (this doesn't
            # self-heal — the next turn on the thread starts from the profile).
            final_prefs = await _prefs_from_checkpoint(graph, thread_id, prior_prefs)
            yield _frame({"type": "narrative", "text": _TURN_FAILED})
            yield _frame({"type": "done", "count": 0})

        # Preferences first: an SSE disconnect between these two loses the
        # second one, and a lost preference is unrecoverable (the user has to
        # restate it), while a lost served-job record self-heals next turn.
        await _persist_prefs(user_id, final_prefs)
        await _record_served_jobs(
            user_id, list(dict.fromkeys(newly_served)), final_fp, match_records
        )

    return StreamingResponse(gen(), media_type="text/event-stream")
