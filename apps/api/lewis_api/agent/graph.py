import logging
from collections.abc import AsyncIterator

from langgraph.config import get_stream_writer
from langgraph.graph import END, START, StateGraph

from lewis_api.agent import prefs_model
from lewis_api.agent.clarify import CLARIFY_TEXT, clarify_reason, stream_clarify_reply
from lewis_api.agent.classify import classify
from lewis_api.agent.experience import suggest_prefs
from lewis_api.agent.matcher.run import match
from lewis_api.agent.narrate import (
    fallback_text,
    stream_job_explanation,
    stream_narrative_results,
)
from lewis_api.agent.routing import route
from lewis_api.agent.state import AgentState
from lewis_api.agent.tracing import langfuse_run_config
from lewis_api.config import get_settings
from lewis_api.jobs_db.repository import fetch_candidates

logger = logging.getLogger(__name__)

_THIN_RESULTS = 3


async def _stream_text(writer, event_type, chunks_source, fallback):
    """Stream chunks, emitting deltas, and fall back if the LLM fails."""
    full = ""
    try:
        async for chunk in chunks_source:
            full += chunk
            writer({"type": f"{event_type}_delta", "text": chunk})
    except Exception:
        logger.exception("%s stream failed; falling back to canned text", event_type)
        full = fallback
    if not full.strip():
        full = fallback
    return full


def _resolve_shown_index(job_ref, shown: list) -> int | None:
    """Bounds-check `job_ref` against what was actually shown.

    `classify()` passes `job_ref` through unvalidated (see its docstring) —
    it can be any JSON type the LLM emitted, not just an in-range `int`. A
    non-int here (e.g. a stray string) would otherwise raise `TypeError` on
    the `- 1` below and crash the turn, so anything that isn't an `int` is
    treated the same as it not having been set at all.
    """
    if not isinstance(job_ref, int):
        job_ref = None
    index = (job_ref or 1) - 1
    if not shown or not 0 <= index < len(shown):
        return None
    return index


def build_graph(llm, session_maker, checkpointer):
    async def ingest(state: AgentState) -> dict:
        return {
            "prefs": state.get("prefs", {}),
            "clarify_count": state.get("clarify_count", 0),
        }

    async def classify_node(state: AgentState) -> dict:
        get_stream_writer()({"type": "status", "text": "Reading your message…"})
        try:
            result = await classify(state["new_message"], state.get("prefs", {}), llm)
        except Exception:
            # Fall back to the old rule rather than surfacing an error.
            logger.warning("classify failed; falling back", exc_info=True)
            result = {
                "intent": "request_jobs",
                "job_ref": None,
                "prefs_stated": {},
                "prefs_retracted": [],
            }
        prefs = prefs_model.merge(
            state.get("prefs", {}), result["prefs_stated"], result["prefs_retracted"]
        )
        return {
            "prefs": prefs,
            "intent": result["intent"],
            "job_ref": result["job_ref"],
        }

    def _proposals(state: AgentState) -> dict:
        """Resume-derived proposals, only while the user hasn't stated a role.

        Read-only: these are never merged into `state["prefs"]` here or
        anywhere downstream. They only ever flow into a clarify *question* —
        merging happens exclusively in `classify_node`, from the user's own
        stated preferences.
        """
        if prefs_model.get(state.get("prefs", {}), "role_family")[0]:
            return {}
        return suggest_prefs(state.get("experience", {}))

    def route_node(state: AgentState) -> str:
        return route(
            state.get("intent", "request_jobs"),
            state.get("prefs", {}),
            pending_offer=state.get("pending_offer"),
            clarify_count=state.get("clarify_count", 0),
            has_proposals=bool(_proposals(state)),
        )

    async def clarify_node(state: AgentState) -> dict:
        writer = get_stream_writer()
        reason, detail = clarify_reason(
            state.get("prefs", {}),
            proposals=_proposals(state),
            thin_results_for=state.get("pending_offer"),
        )
        text = await _stream_text(
            writer,
            "clarify",
            stream_clarify_reply(
                state["new_message"], state.get("prefs", {}), reason, detail, llm
            ),
            CLARIFY_TEXT,
        )
        writer({"type": "clarify", "question": text})
        return {
            "clarify_count": state.get("clarify_count", 0) + 1,
            "clarify_question": text,
            "pending_offer": detail if reason == "relaxation" else None,
        }

    async def search_node(state: AgentState) -> dict:
        writer = get_stream_writer()
        writer({"type": "status", "text": "Searching your matches…"})
        prefs = state.get("prefs", {})
        async with session_maker() as session:
            candidates = await fetch_candidates(
                session, prefs, exclude_urls=set(state.get("served_keys", []))
            )
        results = match(
            candidates,
            prefs,
            state.get("experience", {}),
            max_results=get_settings().max_results,
        )
        logger.info(
            "search funnel: candidates=%d results=%d", len(candidates), len(results)
        )
        thin = len(results) < _THIN_RESULTS
        hard_fields = [
            f for f in prefs_model.PREF_FIELDS if prefs_model.get(prefs, f)[1] == "hard"
        ]
        return {
            "results": results,
            "clarify_count": 0,
            "pending_offer": hard_fields[0] if thin and hard_fields else None,
        }

    async def respond_node(state: AgentState) -> dict:
        writer = get_stream_writer()
        results = state.get("results", [])
        writer({"type": "status", "text": "Writing up what I found…"})
        text = await _stream_text(
            writer,
            "narrative",
            stream_narrative_results(
                results, state.get("prefs", {}), state.get("user_name"), llm
            ),
            fallback_text(len(results)),
        )
        writer({"type": "narrative", "text": text})
        for job in results:
            writer({"type": "result", "job": job})
        return {"shown": results}

    def after_respond(state: AgentState) -> str:
        """Speak the relaxation offer in the same turn as the thin results
        that triggered it, rather than only storing it for next turn's
        routing. The user sees the (few) results first, then the offer to
        loosen the constraint that's excluding more."""
        return "clarify" if state.get("pending_offer") else "end"

    async def explain_node(state: AgentState) -> dict:
        writer = get_stream_writer()
        shown = state.get("shown", [])
        index = _resolve_shown_index(state.get("job_ref"), shown)
        if index is None:
            writer(
                {
                    "type": "narrative",
                    "text": "I'm not sure which role you mean — which one?",
                }
            )
            return {}
        text = await _stream_text(
            writer,
            "narrative",
            stream_job_explanation(shown[index], llm),
            "That one matched the criteria you gave me.",
        )
        writer({"type": "narrative", "text": text})
        return {}

    async def refine_node(state: AgentState) -> dict:
        """Derive preference proposals from a job the user pointed at.

        These proposals are read-only, same as `_proposals()`: they inform
        the clarify question below but are never written into
        `state["prefs"]`. Only a user-confirmed answer, merged next turn by
        `classify_node`, can do that.
        """
        writer = get_stream_writer()
        shown = state.get("shown", [])
        index = _resolve_shown_index(state.get("job_ref"), shown)
        if index is None:
            writer(
                {
                    "type": "narrative",
                    "text": "Which of those should I use as the example?",
                }
            )
            return {}
        job = shown[index]
        proposals = {
            "role_family": {"values": [job["role_family"]], "strength": "soft"},
            "industry": {
                "values": [job.get("industry", "unknown")],
                "strength": "soft",
            },
            "skill_tags": {"values": job.get("skill_tags", [])[:4], "strength": "soft"},
        }
        detail = ", ".join(v for entry in proposals.values() for v in entry["values"])
        text = await _stream_text(
            writer,
            "clarify",
            stream_clarify_reply(
                state["new_message"],
                state.get("prefs", {}),
                "resume_proposal",
                detail,
                llm,
            ),
            f"Want me to weight toward {detail}?",
        )
        writer({"type": "clarify", "question": text})
        return {"clarify_question": text}

    async def converse_node(state: AgentState) -> dict:
        writer = get_stream_writer()
        intent = state.get("intent")
        fallback = (
            "That's outside what I can do — but I can search live job postings "
            "and explain why each one fits. Want me to?"
            if intent == "out_of_scope"
            else "Happy to help — tell me what kind of role you're after."
        )
        text = await _stream_text(
            writer,
            "narrative",
            stream_clarify_reply(
                state["new_message"], state.get("prefs", {}), intent, "", llm
            ),
            fallback,
        )
        writer({"type": "narrative", "text": text})
        return {}

    builder = StateGraph(AgentState)
    builder.add_node("ingest", ingest)
    builder.add_node("classify", classify_node)
    builder.add_node("clarify", clarify_node)
    builder.add_node("refine", refine_node)
    builder.add_node("search", search_node)
    builder.add_node("respond", respond_node)
    builder.add_node("explain", explain_node)
    builder.add_node("converse", converse_node)

    builder.add_edge(START, "ingest")
    builder.add_edge("ingest", "classify")
    builder.add_conditional_edges(
        "classify",
        route_node,
        {
            "clarify": "clarify",
            "refine": "refine",
            "search": "search",
            "explain": "explain",
            "converse": "converse",
        },
    )
    builder.add_edge("search", "respond")
    builder.add_conditional_edges(
        "respond", after_respond, {"clarify": "clarify", "end": END}
    )
    for terminal in ("clarify", "refine", "explain", "converse"):
        builder.add_edge(terminal, END)
    return builder.compile(checkpointer=checkpointer)


async def run_agent(
    graph,
    *,
    user_id: str,
    resume_text: str,
    experience: dict,
    prior_prefs: dict,
    served_keys: list[str],
    message: str,
    thread_id: str,
    user_name: str | None = None,
) -> AsyncIterator[dict]:
    config = {"configurable": {"thread_id": thread_id}}
    config.update(langfuse_run_config(user_id, thread_id))
    inputs = {
        "user_id": user_id,
        "resume_text": resume_text,
        "experience": experience,
        "prefs": prior_prefs,
        "served_keys": served_keys,
        "new_message": message,
        "user_name": user_name,
    }
    shown: list[dict] = []
    async for event in graph.astream(inputs, config, stream_mode="custom"):
        if event.get("type") == "result":
            shown.append(event["job"])
        yield event

    snapshot = await graph.aget_state(config)
    prefs = snapshot.values.get("prefs", {})
    yield {
        "type": "done",
        "count": len(shown),
        "served_keys": [j["url"] for j in shown],
        "match_records": {j["url"]: j.get("match_record", {}) for j in shown},
        "prefs": prefs,
        "prefs_fingerprint": prefs_model.fingerprint(prefs),
    }
