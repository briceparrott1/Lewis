from lewis_api.agent.narrate import (
    _compact,
    fallback_text,
    reason_text,
    stream_job_explanation,
    stream_narrative_results,
)

RESULT = {
    "title": "ML Engineer",
    "company": "Acme",
    "location_city": "San Francisco",
    "score": 9.5,
    "reason_facets": ["role_family", "skill_tags"],
    "match_record": {
        "role_family": {"verdict": "matched", "contribution": 5.0},
        "work_mode": {"verdict": "unknown", "contribution": -0.5},
    },
}


class FakeLLM:
    def __init__(self, chunks):
        self.chunks = chunks
        self.last_user = None

    async def stream(self, system, user):
        self.last_user = user
        for chunk in self.chunks:
            yield chunk


def test_reason_text_names_only_matched_facets():
    assert reason_text(RESULT) == "Matches on role."
    # Never invents a fit the record doesn't have.
    assert "work mode" not in reason_text(RESULT)


def test_reason_text_falls_back_when_nothing_matched():
    assert reason_text({"match_record": {}}).startswith("The closest fit")
    assert reason_text({}).startswith("The closest fit")


def test_compact_exposes_verdicts_not_an_llm_authored_reason():
    compact = _compact([RESULT])[0]
    assert compact["matched"] == ["role_family"]
    assert compact["unknown"] == ["work_mode"]
    assert "reason" not in compact


async def test_narrative_prompt_carries_the_match_record():
    llm = FakeLLM(["Found ", "one."])
    chunks = [c async for c in stream_narrative_results([RESULT], {}, "Brice", llm)]
    assert "".join(chunks) == "Found one."
    assert "role_family" in llm.last_user
    assert "Brice" in llm.last_user


async def test_empty_results_yield_the_no_results_message():
    llm = FakeLLM(["unused"])
    chunks = [c async for c in stream_narrative_results([], {}, None, llm)]
    assert "didn't find" in "".join(chunks)


async def test_explanation_streams_from_a_single_job_record():
    llm = FakeLLM(["Because ", "it matched."])
    chunks = [c async for c in stream_job_explanation(RESULT, llm)]
    assert "".join(chunks) == "Because it matched."
    assert "ML Engineer" in llm.last_user
    # The verdicts must reach the prompt — that's what makes the explanation
    # auditable rather than invented.
    assert "role_family" in llm.last_user
    assert "work_mode" in llm.last_user


def test_fallback_text_pluralizes():
    assert fallback_text(1) == "I found 1 job matching your search."
    assert fallback_text(3) == "I found 3 jobs matching your search."
