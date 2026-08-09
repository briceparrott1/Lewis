import pytest
from langgraph.checkpoint.memory import MemorySaver

from lewis_api.agent.graph import run_agent


class ScriptedLLM:
    """Returns a queued payload per structured() call; fixed text for stream()."""

    def __init__(self, structured_payloads, text="Here you go."):
        self.payloads = list(structured_payloads)
        self.text = text

    async def structured(self, system, user, tool_name, schema):
        return self.payloads.pop(0)

    async def stream(self, system, user):
        yield self.text


JOB = {
    "external_id": "1",
    "url": "https://x.com/a/1",
    "title": "ML Engineer",
    "company": "Acme",
    "role_family": "ml_engineering",
    "seniority": "senior",
    "work_mode": "remote",
    "location_city": "San Francisco",
    "employment_type": "full_time",
    "skill_tags": ["python"],
    "industry": "ai_ml",
    "facets": {},
}


def _fake_session_maker(candidates):
    class _Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

    def maker():
        return _Session()

    return maker, candidates


async def _events(graph, message, **kw):
    return [
        e
        async for e in run_agent(
            graph,
            user_id="u1",
            resume_text="",
            experience={},
            prior_prefs=kw.pop("prefs", {}),
            served_keys=[],
            message=message,
            thread_id="u1:c1",
            user_name="Brice",
            **kw,
        )
    ]


@pytest.fixture
def graph(monkeypatch):
    maker, _ = _fake_session_maker([JOB])

    async def fake_fetch_candidates(session, prefs, *, exclude_urls, limit=500):
        return [JOB]

    import lewis_api.agent.graph as graph_module

    monkeypatch.setattr(graph_module, "fetch_candidates", fake_fetch_candidates)
    return graph_module, maker


async def test_complete_prefs_search_and_emit_results(graph):
    graph_module, maker = graph
    llm = ScriptedLLM(
        [
            {
                "intent": "request_jobs",
                "prefs_stated": {
                    "role_family": {"values": ["ml_engineering"], "strength": "hard"},
                    "locations": {"values": ["San Francisco"], "strength": "soft"},
                    "work_mode": {"values": ["remote"], "strength": "soft"},
                },
            }
        ]
    )
    g = graph_module.build_graph(llm, maker, MemorySaver())
    events = await _events(g, "show me ML roles in SF, remote ok")

    types = [e["type"] for e in events]
    assert "result" in types
    assert types[-1] == "done"
    result = next(e for e in events if e["type"] == "result")
    assert result["job"]["match_record"]["role_family"]["verdict"] == "matched"
    assert events[-1]["prefs_fingerprint"]


async def test_thin_preferences_clarify_instead_of_searching(graph):
    graph_module, maker = graph
    llm = ScriptedLLM([{"intent": "state_preferences", "prefs_stated": {}}])
    g = graph_module.build_graph(llm, maker, MemorySaver())
    events = await _events(g, "hi")

    types = [e["type"] for e in events]
    assert "clarify" in types
    assert "result" not in types


async def test_out_of_scope_converses_without_searching(graph):
    graph_module, maker = graph
    llm = ScriptedLLM([{"intent": "out_of_scope"}], text="I can't apply for you.")
    g = graph_module.build_graph(llm, maker, MemorySaver())
    events = await _events(g, "apply to these for me")

    types = [e["type"] for e in events]
    assert "narrative" in types
    assert "result" not in types


async def test_classify_failure_falls_back_without_erroring(graph):
    graph_module, maker = graph

    class BrokenClassify(ScriptedLLM):
        async def structured(self, system, user, tool_name, schema):
            raise RuntimeError("api down")

    g = graph_module.build_graph(BrokenClassify([]), maker, MemorySaver())
    events = await _events(g, "anything")
    assert events[-1]["type"] == "done"


# --- Deviation 1: the relaxation offer must actually be spoken -------------
#
# Task 14 wired `clarify_reason()` to return a "relaxation" reason when
# `thin_results_for` is set, but nothing in the original graph shape ever
# reached `clarify_node` with `pending_offer` set in the *same* turn results
# were shown: `search -> respond -> END` meant the offer only affected the
# *next* turn's routing, never actual chat output. This test pins that a thin,
# hard-filtered result set produces a spoken `clarify` event alongside the
# `result` events, in one turn.


async def test_thin_hard_filtered_results_speak_a_relaxation_offer(graph):
    graph_module, maker = graph
    llm = ScriptedLLM(
        [
            {
                "intent": "request_jobs",
                "prefs_stated": {
                    "role_family": {"values": ["ml_engineering"], "strength": "hard"},
                    "locations": {"values": ["San Francisco"], "strength": "soft"},
                    "work_mode": {"values": ["remote"], "strength": "soft"},
                },
            }
        ]
    )
    g = graph_module.build_graph(llm, maker, MemorySaver())
    # Prefs are complete enough to search directly (no clarify-first detour);
    # the fixture's fetch_candidates returns a single job, which is below the
    # thin-results threshold on its own.
    events = await _events(g, "show me ML roles in SF, must be ml engineering")

    types = [e["type"] for e in events]
    assert "result" in types
    assert "clarify" in types
    # The offer is spoken after the results it's about, in the same turn.
    assert types.index("result") < types.index("clarify")
    clarify_event = next(e for e in events if e["type"] == "clarify")
    assert clarify_event["question"]


# --- Deviation 2: resume/job-derived proposals never merge without user
# confirmation --------------------------------------------------------------
#
# `refine_node` reads the pointed-at job's facets to build a proposal it asks
# the user about, but must never write them into `state["prefs"]` itself —
# only the user's own next message (via classify_node's merge) may do that.


async def test_refine_reads_job_facets_but_never_merges_them_into_prefs(graph):
    graph_module, maker = graph
    llm = ScriptedLLM(
        [
            {
                "intent": "request_jobs",
                "prefs_stated": {
                    "role_family": {"values": ["ml_engineering"], "strength": "hard"},
                    "locations": {"values": ["San Francisco"], "strength": "soft"},
                    "work_mode": {"values": ["remote"], "strength": "soft"},
                },
            },
            {"intent": "refine_from_example", "job_ref": 1, "prefs_stated": {}},
        ]
    )
    g = graph_module.build_graph(llm, maker, MemorySaver())

    first = await _events(g, "show me ML roles in SF")
    done_1 = next(e for e in first if e["type"] == "done")
    assert "industry" not in done_1["prefs"]

    second = await _events(g, "more like that one", prefs=done_1["prefs"])
    types = [e["type"] for e in second]
    assert "clarify" in types  # the proposal was asked about...

    done_2 = next(e for e in second if e["type"] == "done")
    # ...but the job's industry and skills — read from `shown[0]` to build the
    # question — were never written into prefs without the user confirming.
    assert "industry" not in done_2["prefs"]
    assert "skill_tags" not in done_2["prefs"]
