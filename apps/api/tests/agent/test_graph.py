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
    # The SPA renders `location` and `reason` and POSTs the whole job back to
    # /api/jobs, so both have to be on the wire (they're derived from
    # location_city and the match record — see graph._for_client).
    assert result["job"]["location"] == "San Francisco"
    assert result["job"]["reason"].startswith("Matches on ")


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


class ReasonEchoLLM(ScriptedLLM):
    """Like ScriptedLLM, but stream() echoes its `user` prompt back verbatim.

    `clarify.stream_clarify_reply` embeds `reason: {reason}` and
    `detail: {detail}` in that prompt, so echoing it lets a test observe
    which reason/detail `clarify_reason()` actually resolved to — not just
    that *some* clarify event fired, which would also pass if the offer
    silently degraded into a generic missing_field question.
    """

    async def stream(self, system, user):
        yield user


async def test_thin_hard_filtered_results_speak_a_relaxation_offer(graph):
    graph_module, maker = graph
    llm = ReasonEchoLLM(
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
    # The echoed prompt proves clarify_reason() resolved to "relaxation" on
    # the hard field, not some other reason that happens to also emit a
    # clarify event.
    assert "reason: relaxation" in clarify_event["question"]
    assert "detail: role_family" in clarify_event["question"]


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


# --- Fix round 1, C1: the relaxation offer must fire at most once per hard
# field ----------------------------------------------------------------------
#
# `clarify_node` re-arms `pending_offer` whenever `reason == "relaxation"`,
# and `route()` sends any turn with a `pending_offer` set straight to
# `search` *before* the `clarify_count` cap is even consulted. Combined with
# `search_node` unconditionally recomputing `pending_offer` from `hard_fields
# if thin`, a user who never actually loosens the constraint got the same
# offer forever, with zero results once the one matching job was excluded as
# already-served. This test runs several such "declining" turns — the user
# restates the same hard preference every time — and pins that the offer is
# spoken exactly once.


async def test_relaxation_offer_is_not_repeated_after_being_declined(
    monkeypatch, graph
):
    graph_module, maker = graph

    # Mirrors the real corpus: once a job has been served, fetch_candidates
    # (scoped by `exclude_urls`) won't return it again — unlike the shared
    # `graph` fixture's fetch, which always returns the one job regardless.
    async def fake_fetch_candidates(session, prefs, *, exclude_urls, limit=500):
        return [] if JOB["url"] in exclude_urls else [JOB]

    monkeypatch.setattr(graph_module, "fetch_candidates", fake_fetch_candidates)

    payload = {
        "intent": "request_jobs",
        "prefs_stated": {
            "role_family": {"values": ["ml_engineering"], "strength": "hard"},
            "locations": {"values": ["San Francisco"], "strength": "soft"},
            "work_mode": {"values": ["remote"], "strength": "soft"},
        },
    }
    llm = ScriptedLLM([payload] * 8)
    g = graph_module.build_graph(llm, maker, MemorySaver())

    prefs: dict = {}
    served_keys: list[str] = []
    transcript = []
    for _ in range(8):
        events = [
            e
            async for e in run_agent(
                g,
                user_id="u1",
                resume_text="",
                experience={},
                prior_prefs=prefs,
                served_keys=served_keys,
                message="show me ML roles in SF, must be ml engineering",
                thread_id="u1:c1",
                user_name="Brice",
            )
        ]
        done = next(e for e in events if e["type"] == "done")
        prefs = done["prefs"]
        served_keys = list(dict.fromkeys(served_keys + done["served_keys"]))
        transcript.append([e["type"] for e in events])

    turns_with_offer = [t for t in transcript if "clarify" in t]
    assert len(turns_with_offer) == 1, transcript


# --- Fix round 1, C2: refine_node must not crash on an untagged job --------
#
# `role_family` (and the other facet columns) are nullable by design, and
# `passes_hard` only requires a positive match on facets stated as HARD, so a
# job with role_family=None legitimately reaches `shown` whenever that facet
# isn't a hard preference. The original `refine_node` built
# `proposals["role_family"]["values"] = [None]` unconditionally and then
# `", ".join(...)`-ed over it, raising `TypeError` mid-stream, after results
# had already been sent to the user.
#
# Both tests below therefore state role_family SOFT: a hard one would now
# legitimately exclude the untagged job, nothing would reach `shown`, and the
# refine path this covers would never run.

UNTAGGED_JOB = {
    "external_id": "2",
    "url": "https://x.com/a/2",
    "title": "Mystery Role",
    "company": "Acme",
    "role_family": None,
    "seniority": "senior",
    "work_mode": "remote",
    "location_city": "San Francisco",
    "employment_type": "full_time",
    "skill_tags": ["python"],
    "industry": "ai_ml",
    "facets": {},
}

FULLY_UNTAGGED_JOB = {
    **UNTAGGED_JOB,
    "external_id": "3",
    "url": "https://x.com/a/3",
    "industry": "unknown",
    "skill_tags": [],
}


async def test_refine_on_a_job_with_no_role_family_does_not_crash(monkeypatch, graph):
    graph_module, maker = graph

    async def fake_fetch_candidates(session, prefs, *, exclude_urls, limit=500):
        return [UNTAGGED_JOB]

    monkeypatch.setattr(graph_module, "fetch_candidates", fake_fetch_candidates)

    llm = ScriptedLLM(
        [
            {
                "intent": "request_jobs",
                "prefs_stated": {
                    "role_family": {"values": ["ml_engineering"], "strength": "soft"},
                    "locations": {"values": ["San Francisco"], "strength": "soft"},
                    "work_mode": {"values": ["remote"], "strength": "soft"},
                },
            },
            {"intent": "refine_from_example", "job_ref": 1, "prefs_stated": {}},
        ]
    )
    g = graph_module.build_graph(llm, maker, MemorySaver())

    first = await _events(g, "show me ML roles in SF")
    # A soft role_family preference demotes the untagged job but keeps it, so
    # it reaches `shown` and the refine path below has something to refine on.
    assert any(e["type"] == "result" for e in first)

    # Would previously raise TypeError: sequence item 0: expected str
    # instance, NoneType found.
    second = await _events(
        g,
        "more like that one",
        prefs=next(e for e in first if e["type"] == "done")["prefs"],
    )
    assert second[-1]["type"] == "done"
    types = [e["type"] for e in second]
    # industry/skill_tags are still usable, so a (narrower) proposal is
    # still offered — role_family is just silently dropped, not crashed on.
    assert "clarify" in types


async def test_refine_on_a_fully_untagged_job_falls_back_without_crashing(
    monkeypatch, graph
):
    graph_module, maker = graph

    async def fake_fetch_candidates(session, prefs, *, exclude_urls, limit=500):
        return [FULLY_UNTAGGED_JOB]

    monkeypatch.setattr(graph_module, "fetch_candidates", fake_fetch_candidates)

    llm = ScriptedLLM(
        [
            {
                "intent": "request_jobs",
                "prefs_stated": {
                    "role_family": {"values": ["ml_engineering"], "strength": "soft"},
                    "locations": {"values": ["San Francisco"], "strength": "soft"},
                    "work_mode": {"values": ["remote"], "strength": "soft"},
                },
            },
            {"intent": "refine_from_example", "job_ref": 1, "prefs_stated": {}},
        ]
    )
    g = graph_module.build_graph(llm, maker, MemorySaver())

    first = await _events(g, "show me ML roles in SF")
    assert any(e["type"] == "result" for e in first)
    second = await _events(
        g,
        "more like that one",
        prefs=next(e for e in first if e["type"] == "done")["prefs"],
    )
    assert second[-1]["type"] == "done"
    # Nothing usable on the job at all: falls back to a narrative prompt
    # instead of a (nonsensical, empty) clarify question.
    types = [e["type"] for e in second]
    assert "narrative" in types
    assert "clarify" not in types


# --- Fix round 1, I1: resume-derived proposals (not just job-derived ones)
# must never merge into prefs without confirmation ---------------------------
#
# Every other graph test hardcodes `experience={}`, so `suggest_prefs()`
# always returns `{}` and the resume-proposal path — the career-changer case
# Deviation 2 exists for — never actually executes at graph level. This test
# supplies non-empty `experience` directly via `run_agent` (bypassing the
# `_events` helper, which hardcodes `experience={}`) so `_proposals()` is
# non-empty and `clarify_node` takes the `resume_proposal` branch.


async def test_resume_derived_proposals_never_merge_into_prefs(graph):
    graph_module, maker = graph
    llm = ScriptedLLM([{"intent": "state_preferences", "prefs_stated": {}}])
    g = graph_module.build_graph(llm, maker, MemorySaver())

    events = [
        e
        async for e in run_agent(
            g,
            user_id="u1",
            resume_text="",
            experience={
                "role_families": ["design"],
                "skills": ["figma"],
                "seniority": "senior",
            },
            prior_prefs={},
            served_keys=[],
            message="hi",
            thread_id="u1:c1",
            user_name="Brice",
        )
    ]

    types = [e["type"] for e in events]
    assert "clarify" in types  # the resume proposal was asked about...

    done = next(e for e in events if e["type"] == "done")
    # ...but never merged into prefs without the user confirming it.
    assert "role_family" not in done["prefs"]
    assert "skill_tags" not in done["prefs"]
    assert "seniority" not in done["prefs"]


# --- Final review, I2: the resume proposal is asked once, not forever -------
#
# `_proposals()` is non-empty for as long as the resume suggests a role family
# the user hasn't stated, and nothing cleared it. `search_node` resets
# `clarify_count`, so routing cycled clarify... up to the cap, one search, reset,
# and the identical question again — with no escape but stating a role_family.
# Declining didn't help. Raising MAX_CONSECUTIVE_CLARIFIES only lengthens that
# cycle, which is why the fix is the content-keyed latch, not the cap.

CAREER_CHANGER = {
    "role_families": ["design"],
    "skills": ["figma"],
    "seniority": "senior",
}


async def _turn(graph, message, prefs, experience):
    return [
        e
        async for e in run_agent(
            graph,
            user_id="u1",
            resume_text="",
            experience=experience,
            prior_prefs=prefs,
            served_keys=[],
            message=message,
            thread_id="u1:c1",
            user_name="Brice",
        )
    ]


async def test_the_resume_proposal_question_is_asked_only_once(graph):
    graph_module, maker = graph
    # ReasonEchoLLM echoes the clarify prompt, so a turn's clarify reason is
    # observable — "reason: resume_proposal" vs some other question.
    llm = ReasonEchoLLM([{"intent": "state_preferences", "prefs_stated": {}}] * 9)
    g = graph_module.build_graph(llm, maker, MemorySaver())

    prefs: dict = {}
    reasons = []
    for _ in range(9):
        events = await _turn(g, "I'm not sure yet", prefs, CAREER_CHANGER)
        prefs = next(e for e in events if e["type"] == "done")["prefs"]
        clarify = next((e for e in events if e["type"] == "clarify"), None)
        if clarify and "reason: resume_proposal" in clarify["question"]:
            reasons.append("resume_proposal")

    assert len(reasons) == 1, reasons


async def test_a_new_resume_with_a_different_proposal_asks_again(graph):
    graph_module, maker = graph
    llm = ReasonEchoLLM([{"intent": "state_preferences", "prefs_stated": {}}] * 4)
    g = graph_module.build_graph(llm, maker, MemorySaver())

    asked = 0
    # Turns 2 and 3 still clarify, but for some other reason: the proposal is
    # latched, so `_proposals()` is empty and `has_proposals` is False. Turn 4
    # asks again purely because the new resume produces a different proposal
    # key — the latch is keyed on content, not on a boolean.
    experiences = [
        CAREER_CHANGER,
        CAREER_CHANGER,
        CAREER_CHANGER,
        {**CAREER_CHANGER, "role_families": ["ml_engineering"]},  # new resume
    ]
    prefs: dict = {}
    for experience in experiences:
        events = await _turn(g, "I'm not sure yet", prefs, experience)
        prefs = next(e for e in events if e["type"] == "done")["prefs"]
        clarify = next((e for e in events if e["type"] == "clarify"), None)
        if clarify and "reason: resume_proposal" in clarify["question"]:
            asked += 1

    assert asked == 2  # once per distinct proposal, not once per turn
