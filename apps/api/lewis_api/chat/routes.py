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


def _frame(event: dict) -> str:
    return f"event: {event['type']}\ndata: {json.dumps(event)}\n\n"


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
        async for event in run_agent(
            graph,
            user_id=str(user_id),
            resume_text=resume_text,
            experience=experience,
            prior_prefs=prior_prefs,
            served_keys=served_keys,
            message=body.message,
            thread_id=thread_id,
            user_name=user_name,
        ):
            if event["type"] == "done":
                newly_served = event.get("served_keys", [])
                match_records = event.get("match_records", {})
                final_prefs = event.get("prefs", prior_prefs)
                final_fp = event.get("prefs_fingerprint", current_fp)
                if not isinstance(newly_served, list):
                    newly_served = []
                # Filter per element, not just the container: a single
                # malformed key (e.g. a non-string) must not void the whole
                # turn's persistence via a DB-layer error on that one row.
                newly_served = [k for k in newly_served if isinstance(k, str)]
                if not isinstance(match_records, dict):
                    match_records = {}
                if not isinstance(final_prefs, dict):
                    final_prefs = prior_prefs
            yield _frame(event)

        # Use a fresh, request-independent session: the request-scoped `session`
        # may already be torn down by the time the stream finishes.
        #
        # A job can legitimately be re-served under a new fingerprint once a
        # hard preference changes (that's the point of fingerprint scoping),
        # which collides on the `(user_id, job_key)` primary key. Upsert
        # instead of insert so a re-serve updates the existing row (new
        # fingerprint, new match_record, bumped served_at) rather than
        # raising `IntegrityError`.
        #
        # The served-job write and the prefs write are deliberately two
        # separate sessions/transactions: they record unrelated state, and a
        # failure in one (e.g. a bad row) must never roll back the other —
        # previously they shared a transaction, so a served-job write failure
        # silently discarded the user's just-stated preference change too.
        deduped = list(dict.fromkeys(newly_served))
        async with async_session_maker() as write_session:
            try:
                for key in deduped:
                    stmt = (
                        pg_insert(ServedJob)
                        .values(
                            user_id=user_id,
                            job_key=key,
                            prefs_fingerprint=final_fp,
                            match_record=match_records.get(key, {}),
                        )
                        .on_conflict_do_update(
                            index_elements=["user_id", "job_key"],
                            set_={
                                "prefs_fingerprint": final_fp,
                                "match_record": match_records.get(key, {}),
                                "served_at": func.now(),
                            },
                        )
                    )
                    await write_session.execute(stmt)
                await write_session.commit()
            except Exception:
                logger.exception("Failed to record served jobs for user %s", user_id)
                await write_session.rollback()

        async with async_session_maker() as write_session:
            try:
                write_profile = await write_session.get(UserProfile, user_id)
                if write_profile is None:
                    write_profile = UserProfile(
                        user_id=user_id, structured_prefs=final_prefs
                    )
                    write_session.add(write_profile)
                else:
                    write_profile.structured_prefs = final_prefs
                await write_session.commit()
            except Exception:
                logger.exception("Failed to persist preferences for user %s", user_id)
                await write_session.rollback()

    return StreamingResponse(gen(), media_type="text/event-stream")
