import pytest
from sqlalchemy import select

import lewis_api.chat.routes as chat_routes
from lewis_api.db.models import ServedJob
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
