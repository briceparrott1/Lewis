from types import SimpleNamespace

import pytest
from langgraph.checkpoint.memory import MemorySaver
from sqlalchemy import select

import lewis_api.agent.graph as graph_module
import lewis_api.chat.routes as chat_routes
from lewis_api.db.models import ServedJob, UserProfile
from lewis_api.main import app


async def _signup(client, email="chat@e.com"):
    await client.post("/api/auth/signup", json={"email": email, "password": "hunter2"})


@pytest.mark.asyncio
async def test_chat_streams_events_and_requires_auth(client, monkeypatch):
    # unauthenticated
    r = await client.post("/api/chat", json={"message": "hi", "conversation_id": "c1"})
    assert r.status_code == 401

    async def fake_run_agent(*args, **kwargs):
        yield {"type": "status", "text": "Scanning…"}
        yield {
            "type": "result",
            "job": {
                "title": "FDE",
                "url": "u",
                "company": "Ramp",
                "location": "SF",
                "score": 90,
                "reason": "x",
                "source": "ashby",
            },
        }
        yield {"type": "done", "count": 1, "served_keys": ["u"]}

    monkeypatch.setattr(chat_routes, "run_agent", fake_run_agent)

    # httpx's ASGITransport doesn't run the app lifespan, so agent_graph is
    # never set on app.state; the monkeypatched run_agent ignores it anyway.
    app.state.agent_graph = object()

    await _signup(client)
    r = await client.post(
        "/api/chat", json={"message": "FDE in SF", "conversation_id": "c1"}
    )
    assert r.status_code == 200
    body = r.text
    assert "event: status" in body and "event: result" in body and "event: done" in body
    # served_jobs recorded
    jobs = await client.get("/api/jobs")  # not saved automatically
    assert jobs.status_code == 200


@pytest.mark.asyncio
async def test_chat_calls_run_agent_with_its_real_keyword_arguments(
    client, monkeypatch
):
    """Regression guard: the other fakes in this file take `**kwargs` and so
    can't catch a call site missing (or misnaming) a required keyword-only
    argument of `run_agent` — which is exactly how `routes.py` shipped
    without `experience=` at one point, undetected by this suite. This fake
    mirrors `run_agent`'s real signature with no catch-all, so a mismatched
    call site raises `TypeError` here too."""
    await _signup(client, "kwargs@e.com")

    async def fake_run_agent(
        graph,
        *,
        user_id,
        resume_text,
        experience,
        prior_prefs,
        served_keys,
        message,
        thread_id,
        user_name=None,
    ):
        yield {"type": "done", "count": 0, "served_keys": []}

    monkeypatch.setattr(chat_routes, "run_agent", fake_run_agent)
    app.state.agent_graph = object()

    r = await client.post("/api/chat", json={"message": "hi", "conversation_id": "c1"})
    assert r.status_code == 200
    assert "event: done" in r.text


@pytest.mark.asyncio
async def test_chat_passes_user_name_to_agent(client, monkeypatch):
    await _signup(client, "named@e.com")
    await client.put("/api/profile/name", json={"name": "Brice"})

    captured = {}

    async def fake_run_agent(*args, **kwargs):
        captured.update(kwargs)
        yield {"type": "done", "count": 0, "served_keys": []}

    monkeypatch.setattr(chat_routes, "run_agent", fake_run_agent)
    app.state.agent_graph = object()

    r = await client.post("/api/chat", json={"message": "hi", "conversation_id": "c1"})
    assert r.status_code == 200
    assert captured["user_name"] == "Brice"


@pytest.mark.asyncio
async def test_chat_seeds_prior_prefs_from_profile_and_persists_final_prefs(
    client, monkeypatch
):
    await _signup(client, "prefs@e.com")
    captured = []

    new_prefs = {"role_family": {"values": ["fde"], "strength": "soft"}}

    async def fake_run_agent(*args, **kwargs):
        captured.append(kwargs["prior_prefs"])
        yield {
            "type": "done",
            "count": 0,
            "served_keys": [],
            "prefs": new_prefs,
        }

    monkeypatch.setattr(chat_routes, "run_agent", fake_run_agent)
    app.state.agent_graph = object()

    r1 = await client.post(
        "/api/chat", json={"message": "fde jobs", "conversation_id": "c1"}
    )
    assert r1.status_code == 200
    assert captured[0] == {}  # nothing stored yet

    prof = await client.get("/api/profile")
    assert prof.json()["structured_prefs"] == new_prefs

    # New conversation_id (simulates "New chat") — prefs must still carry over
    r2 = await client.post(
        "/api/chat", json={"message": "anything else", "conversation_id": "c2"}
    )
    assert r2.status_code == 200
    assert captured[1] == new_prefs


@pytest.mark.asyncio
async def test_served_jobs_persist_fingerprint_and_match_record(
    client, db_session, monkeypatch
):
    async def fake_run_agent(graph, **kwargs):
        yield {
            "type": "result",
            "job": {"url": "https://x.com/a/1", "title": "ML Engineer"},
        }
        yield {
            "type": "done",
            "count": 1,
            "served_keys": ["https://x.com/a/1"],
            "match_records": {
                "https://x.com/a/1": {"role_family": {"verdict": "matched"}}
            },
            "prefs": {
                "role_family": {"values": ["ml_engineering"], "strength": "hard"}
            },
            "prefs_fingerprint": "fp-abc",
        }

    monkeypatch.setattr(chat_routes, "run_agent", fake_run_agent)
    app.state.agent_graph = object()

    await client.post(
        "/api/auth/signup", json={"email": "a@b.com", "password": "pw12345678"}
    )
    resp = await client.post(
        "/api/chat", json={"message": "ml roles", "conversation_id": "c1"}
    )
    assert resp.status_code == 200

    served = (await db_session.scalars(select(ServedJob))).all()
    assert len(served) == 1
    assert served[0].prefs_fingerprint == "fp-abc"
    assert served[0].match_record["role_family"]["verdict"] == "matched"


@pytest.mark.asyncio
async def test_reserve_after_hard_pref_change_upserts_and_survives_alongside_prefs(
    client, db_session, monkeypatch
):
    """Fix round 1 / C1 regression test.

    Before the fix: re-serving the same job under a new fingerprint hit the
    `(user_id, job_key)` primary key, raised IntegrityError inside the same
    transaction as the prefs write, and the rollback silently discarded the
    user's just-stated preference change (200 to the client, prefs reverted
    server-side). This proves both halves are fixed: the served_job row is
    upserted (one row, new fingerprint) and the prefs update survives."""
    events = []

    async def fake_run_agent(graph, **kwargs):
        yield events.pop(0)

    monkeypatch.setattr(chat_routes, "run_agent", fake_run_agent)
    app.state.agent_graph = object()

    await client.post(
        "/api/auth/signup", json={"email": "reserve@e.com", "password": "hunter22"}
    )

    # Turn 1: hard pref A, serves job X under fingerprint A.
    events.append(
        {
            "type": "done",
            "count": 1,
            "served_keys": ["https://x.com/a/1"],
            "match_records": {"https://x.com/a/1": {"role_family": "matched"}},
            "prefs": {
                "role_family": {"values": ["ml_engineering"], "strength": "hard"}
            },
            "prefs_fingerprint": "fp-A",
        }
    )
    r1 = await client.post(
        "/api/chat", json={"message": "ml roles", "conversation_id": "c1"}
    )
    assert r1.status_code == 200

    db_session.expire_all()
    served = (await db_session.scalars(select(ServedJob))).all()
    assert len(served) == 1
    assert served[0].prefs_fingerprint == "fp-A"

    # Turn 2: user changes the hard pref to B — job X is eligible again and
    # gets re-served under fingerprint B.
    events.append(
        {
            "type": "done",
            "count": 1,
            "served_keys": ["https://x.com/a/1"],
            "match_records": {"https://x.com/a/1": {"role_family": "matched"}},
            "prefs": {
                "role_family": {"values": ["backend_engineering"], "strength": "hard"}
            },
            "prefs_fingerprint": "fp-B",
        }
    )
    r2 = await client.post(
        "/api/chat", json={"message": "actually backend roles", "conversation_id": "c1"}
    )
    assert r2.status_code == 200

    # The served_job row was upserted, not duplicated or rejected.
    db_session.expire_all()
    served = (await db_session.scalars(select(ServedJob))).all()
    assert len(served) == 1
    assert served[0].job_key == "https://x.com/a/1"
    assert served[0].prefs_fingerprint == "fp-B"

    # The preference change survives — this is the part that used to be
    # silently rolled back by the served_job IntegrityError.
    prof = await client.get("/api/profile")
    assert prof.json()["structured_prefs"] == {
        "role_family": {"values": ["backend_engineering"], "strength": "hard"}
    }


@pytest.mark.asyncio
async def test_malformed_served_key_element_does_not_void_the_turns_persistence(
    client, db_session, monkeypatch
):
    """Fix round 1 / I1 regression test. A non-string element in served_keys
    used to raise inside the shared write transaction, discarding the valid
    served key AND the prefs update for the whole turn. Filtering per
    element (not just checking the list container) fixes this."""

    async def fake_run_agent(graph, **kwargs):
        yield {
            "type": "done",
            "count": 2,
            "served_keys": ["https://x.com/a/1", 5],
            "match_records": {"https://x.com/a/1": {"role_family": "matched"}},
            "prefs": {
                "role_family": {"values": ["ml_engineering"], "strength": "hard"}
            },
            "prefs_fingerprint": "fp-abc",
        }

    monkeypatch.setattr(chat_routes, "run_agent", fake_run_agent)
    app.state.agent_graph = object()

    await client.post(
        "/api/auth/signup", json={"email": "malformed@e.com", "password": "hunter22"}
    )
    resp = await client.post(
        "/api/chat", json={"message": "ml roles", "conversation_id": "c1"}
    )
    assert resp.status_code == 200

    served = (await db_session.scalars(select(ServedJob))).all()
    assert [s.job_key for s in served] == ["https://x.com/a/1"]

    prof = await client.get("/api/profile")
    assert prof.json()["structured_prefs"] == {
        "role_family": {"values": ["ml_engineering"], "strength": "hard"}
    }


@pytest.mark.asyncio
async def test_chat_tolerates_a_legacy_flat_structured_prefs_row(
    client, db_session, monkeypatch
):
    """Fix round 1 / I2 regression test. A `structured_prefs` row written
    before the strength-carrying shape existed (bare lists per field) used to
    crash `prefs_model.fingerprint()` with AttributeError, 500ing every chat
    request for that user with no migration path. `prefs_model.get()` now
    degrades a non-dict entry to unstated instead of raising."""
    signup = await client.post(
        "/api/auth/signup", json={"email": "legacy@e.com", "password": "hunter22"}
    )
    user_id = signup.json()["id"]

    db_session.add(
        UserProfile(
            user_id=user_id,
            structured_prefs={
                "role_keywords": ["fde"],
                "locations": ["SF"],
                "seniority": "senior",
            },
        )
    )
    await db_session.commit()

    async def fake_run_agent(graph, **kwargs):
        yield {"type": "done", "count": 0, "served_keys": []}

    monkeypatch.setattr(chat_routes, "run_agent", fake_run_agent)
    app.state.agent_graph = object()

    resp = await client.post(
        "/api/chat", json={"message": "anything", "conversation_id": "c1"}
    )
    assert resp.status_code == 200


@pytest.mark.asyncio
async def test_a_node_raising_mid_turn_still_answers_and_still_saves_prefs(
    client, db_session, monkeypatch
):
    """Final-review I5 regression test.

    An exception from any graph node escaped the `async for`, so both
    write-backs were skipped and the client got no narrative, no clarify and
    no done frame — the user saw their own message and nothing else, with
    their just-stated preferences silently dropped.

    The fake raises BEFORE any `done` event, which is the only ordering
    `run_agent` can actually produce: it yields `done` after `graph.astream`
    completes, so a node exception always propagates first. The turn's prefs
    are therefore never on the wire, and the route has to read them back out
    of the checkpoint — which is what `aget_state` stands in for here.
    """
    new_prefs = {"role_family": {"values": ["ml_engineering"], "strength": "hard"}}

    async def fake_run_agent(graph, **kwargs):
        yield {"type": "status", "text": "Searching your matches…"}
        raise RuntimeError("narration blew up")

    class FakeGraph:
        """Only the checkpoint read the failure path uses."""

        async def aget_state(self, config):
            assert config["configurable"]["thread_id"].endswith(":c1")
            return SimpleNamespace(values={"prefs": new_prefs})

    monkeypatch.setattr(chat_routes, "run_agent", fake_run_agent)
    app.state.agent_graph = FakeGraph()

    await client.post(
        "/api/auth/signup", json={"email": "boom@e.com", "password": "hunter22"}
    )
    resp = await client.post(
        "/api/chat", json={"message": "ml roles", "conversation_id": "c1"}
    )
    assert resp.status_code == 200
    # The user is told something, and the client's stream terminates cleanly.
    assert "event: narrative" in resp.text
    assert "Something went wrong on my end" in resp.text
    assert "event: done" in resp.text

    # ...and the turn's preferences were still written, recovered from the
    # checkpoint rather than from a `done` event that never arrived.
    prof = await client.get("/api/profile")
    assert prof.json()["structured_prefs"] == new_prefs


@pytest.mark.asyncio
async def test_prefs_survive_a_real_node_failure_in_a_real_graph(client, monkeypatch):
    """The same guarantee, with no fake in the agent at all.

    `run_agent`, `build_graph` and the checkpointer are the real ones; only
    the LLM and `fetch_candidates` are stubbed, and `fetch_candidates` is
    sabotaged so `search_node` raises exactly the way a live failure would.
    This is the test the fake above can't be: it pins the real event ordering
    instead of asserting against a hand-written one.
    """

    class ScriptedLLM:
        async def structured(self, system, user, tool_name, schema):
            return {
                "intent": "request_jobs",
                "prefs_stated": {
                    "role_family": {"values": ["ml_engineering"], "strength": "hard"},
                    "locations": {"values": ["San Francisco"], "strength": "hard"},
                    "work_mode": {"values": ["remote"], "strength": "soft"},
                },
            }

        async def stream(self, system, user):
            yield "…"

    async def exploding_fetch_candidates(session, prefs, *, exclude_urls, limit=5000):
        raise RuntimeError("the database went away mid-turn")

    monkeypatch.setattr(graph_module, "fetch_candidates", exploding_fetch_candidates)

    class _NullSession:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

    def session_maker():
        return _NullSession()

    app.state.agent_graph = graph_module.build_graph(
        ScriptedLLM(), session_maker, MemorySaver()
    )

    await client.post(
        "/api/auth/signup", json={"email": "realboom@e.com", "password": "hunter22"}
    )
    resp = await client.post(
        "/api/chat",
        json={"message": "ml roles in SF, remote", "conversation_id": "c1"},
    )
    assert resp.status_code == 200
    assert "Something went wrong on my end" in resp.text
    assert "event: done" in resp.text

    prof = await client.get("/api/profile")
    assert prof.json()["structured_prefs"] == {
        "role_family": {"values": ["ml_engineering"], "strength": "hard"},
        "locations": {"values": ["San Francisco"], "strength": "hard"},
        "work_mode": {"values": ["remote"], "strength": "soft"},
    }


@pytest.mark.asyncio
async def test_prefs_are_written_before_served_jobs(client, monkeypatch):
    """Final-review I6. Both writes happen after the last yield, so an SSE
    disconnect between them loses the second one. Preferences must not be
    the second one: losing them is unrecoverable, while a lost served-job
    record self-heals next turn (the fingerprint join is fail-open)."""
    order = []

    original_prefs = chat_routes._persist_prefs
    original_served = chat_routes._record_served_jobs

    async def spy_prefs(*args, **kwargs):
        order.append("prefs")
        return await original_prefs(*args, **kwargs)

    async def spy_served(*args, **kwargs):
        order.append("served")
        return await original_served(*args, **kwargs)

    monkeypatch.setattr(chat_routes, "_persist_prefs", spy_prefs)
    monkeypatch.setattr(chat_routes, "_record_served_jobs", spy_served)

    async def fake_run_agent(graph, **kwargs):
        yield {
            "type": "done",
            "count": 1,
            "served_keys": ["https://x.com/a/1"],
            "prefs": {
                "role_family": {"values": ["ml_engineering"], "strength": "hard"}
            },
            "prefs_fingerprint": "fp-abc",
        }

    monkeypatch.setattr(chat_routes, "run_agent", fake_run_agent)
    app.state.agent_graph = object()

    await client.post(
        "/api/auth/signup", json={"email": "order@e.com", "password": "hunter22"}
    )
    resp = await client.post(
        "/api/chat", json={"message": "ml roles", "conversation_id": "c1"}
    )
    assert resp.status_code == 200
    assert order == ["prefs", "served"]


@pytest.mark.asyncio
async def test_a_turn_serving_nothing_does_not_open_a_write_session(
    client, monkeypatch
):
    """The served-job write opened a session and issued a no-op commit on
    every turn that showed no jobs — which is most of them."""
    opened = []
    real_maker = chat_routes.async_session_maker

    def counting_maker():
        opened.append(1)
        return real_maker()

    async def fake_run_agent(graph, **kwargs):
        yield {"type": "done", "count": 0, "served_keys": [], "prefs": {}}

    monkeypatch.setattr(chat_routes, "run_agent", fake_run_agent)
    app.state.agent_graph = object()
    await client.post(
        "/api/auth/signup", json={"email": "empty@e.com", "password": "hunter22"}
    )

    monkeypatch.setattr(chat_routes, "async_session_maker", counting_maker)
    resp = await client.post(
        "/api/chat", json={"message": "hi", "conversation_id": "c1"}
    )
    assert resp.status_code == 200
    assert len(opened) == 1  # prefs only
