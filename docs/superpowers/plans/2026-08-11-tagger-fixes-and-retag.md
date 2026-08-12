# Tagger Fixes and Full Re-tag Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make the job tagger populate the facets it is already asked for — compensation, location, and the sparse facets — then re-tag the whole corpus through the Message Batches API at half price.

**Architecture:** Four independent tagger corrections (prompt payload, schema requiredness, `_clean` validation, description caps) land first behind the existing `TAXONOMY_VERSION = 1`, so CI stays green and nothing is re-tagged yet. `tag_untagged` then moves from a synchronous per-batch loop to Message Batches submit → poll → collect, gaining a failure counter and a spend cap. The version bump to `2` lands last, in its own PR alongside a regenerated golden fixture, because the fixture test asserts the two agree.

**Tech Stack:** Python 3.12, SQLAlchemy 2.x async, Anthropic Python SDK (`claude-haiku-4-5-20251001`), pytest + pytest-asyncio, Postgres 16.

## Global Constraints

- Formatting: Black (88 cols), imports sorted by Ruff. `uv run ruff check .` and `uv run black --check .` must pass.
- Every task ends with `uv run pytest -q` green from `apps/api`. Baseline at plan start: **245 passed**.
- Description cap is **8,000 characters**, applied in `posting_to_row` only. Not unbounded. (Task 4 originally applied it in the two fetchers as well; that made `posting_to_row`'s truncation warning unreachable, since the fetchers had already clipped to exactly the cap. Superseded mid-plan — the fetchers no longer truncate.)
- Tagger model is `claude-haiku-4-5-20251001` — $1/M input, $5/M output, 200K context. Batch size stays **20**.
- `TAXONOMY_VERSION` stays at **1** for Tasks 1–7. It becomes **2** only in Task 8.
- Do **not** add `cache_control` anywhere in the tagger. The system prompt is ~50 tokens against Haiku 4.5's 4,096-token minimum cacheable prefix, so it would silently do nothing.
- Location casing is preserved as the model emits it. `_verdict` and the SQL prefilter both case-fold; stored case affects only what the SPA renders.

## File Structure

| File | Responsibility | Tasks |
|---|---|---|
| `lewis_api/agent/taxonomy.py` | Adds `LOCATION_FORMAT`; makes location fields required in `job_facet_schema()`; holds `TAXONOMY_VERSION` | 1, 2, 8 |
| `lewis_api/ingest/tagger.py` | Prompt payload, `_clean` validation, batches rewrite of `tag_untagged` | 1, 2, 3, 6 |
| `lewis_api/agent/classify.py` | Imports `LOCATION_FORMAT` into its system prompt | 1 |
| `lewis_api/agent/sources/greenhouse.py` | 8,000-char description cap | 4 |
| `lewis_api/agent/sources/ashby.py` | 8,000-char description cap | 4 |
| `lewis_api/jobs_db/normalize.py` | 8,000-char storage cap | 4 |
| `lewis_api/agent/llm.py` | `structured_batch` on the `LLM` protocol and `AnthropicLLM` | 5 |
| `lewis_api/ingest/pipeline.py` | `IngestReport.jobs_tag_failed`; threads `max_tag` through | 6, 7 |
| `scripts/seed_jobs.py` | `--max-tag` flag | 7 |
| `tests/fixtures/tagged_jobs.json` | Regenerated after the re-tag | 8 |

---

## Task 1: Shared location format rule

`locations` is the only facet that is free text on both sides of a comparison. Every other facet is clamped to a shared vocabulary, which is what makes `_verdict`'s case-folded equality safe. This task constrains both generators at the prompt level instead, from one constant they both import — so they cannot drift the way `'CA'` and `'California'` already drifted inside the tagger's own output.

**Files:**
- Modify: `apps/api/lewis_api/agent/taxonomy.py` (add `LOCATION_FORMAT` after `TAXONOMY_VERSION`)
- Modify: `apps/api/lewis_api/ingest/tagger.py:21-26` (`_SYSTEM`)
- Modify: `apps/api/lewis_api/agent/classify.py:37-54` (`_SYSTEM`)
- Test: `apps/api/tests/agent/test_taxonomy.py`

**Interfaces:**
- Consumes: nothing.
- Produces: `taxonomy.LOCATION_FORMAT: str` — a prompt fragment imported by both `tagger._SYSTEM` and `classify._SYSTEM`.

- [ ] **Step 1: Write the failing test**

Append to `apps/api/tests/agent/test_taxonomy.py`:

```python
def test_location_format_is_shared_by_both_extractors():
    """The tagger and the classifier must state the same location rule.

    `locations` is the one facet with no shared vocabulary, so a case-folded
    string comparison is only safe if both sides were told to emit the same
    format. Importing one constant is what stops them drifting.
    """
    from lewis_api.agent import classify
    from lewis_api.ingest import tagger

    assert taxonomy.LOCATION_FORMAT in tagger._SYSTEM
    assert taxonomy.LOCATION_FORMAT in classify._SYSTEM
    # Pin the specific ambiguities that bit us: the fixture contained region
    # as both 'CA' and 'California'.
    assert "New York" in taxonomy.LOCATION_FORMAT
    assert "California" in taxonomy.LOCATION_FORMAT
    assert "United States" in taxonomy.LOCATION_FORMAT
```

- [ ] **Step 2: Run test to verify it fails**

Run: `cd apps/api && uv run pytest tests/agent/test_taxonomy.py::test_location_format_is_shared_by_both_extractors -v`
Expected: FAIL with `AttributeError: module 'lewis_api.agent.taxonomy' has no attribute 'LOCATION_FORMAT'`

- [ ] **Step 3: Add the constant**

In `apps/api/lewis_api/agent/taxonomy.py`, immediately after `TAXONOMY_VERSION = 1`:

```python
# The one facet with no closed vocabulary on either side. `matcher.score._verdict`
# compares locations by case-folded string equality, so a "NYC" preference is a
# mismatch against a "New York City" tag — there is no alias table behind it.
# Both generators are therefore constrained at the prompt instead, from this one
# string, so the tagger and the classifier cannot drift apart.
LOCATION_FORMAT = (
    "Location format: write every place name in full English, with no "
    "abbreviations and no state or country suffix on the city. "
    'Use "New York" (not "NYC" or "New York City"), "San Francisco" (not "SF"), '
    '"California" (not "CA"), "United States" (not "US" or "USA").'
)
```

- [ ] **Step 4: Wire it into the tagger's system prompt**

In `apps/api/lewis_api/ingest/tagger.py`, replace the `_SYSTEM` assignment:

```python
_SYSTEM = (
    "Tag each job posting with facets drawn ONLY from the allowed values in the "
    "schema. Use 'unknown' when the posting gives no clear signal — never guess. "
    "skill_tags: include only skills the posting explicitly mentions. "
    "Return one entry per job, echoing its external_id.\n\n"
    + taxonomy.LOCATION_FORMAT
    + "\nFor location fields specifically, return null only when the posting "
    "truly gives no signal — do not omit the field."
)
```

- [ ] **Step 5: Wire it into the classifier's system prompt**

In `apps/api/lewis_api/agent/classify.py`, replace the final line of the `_SYSTEM` string so it reads:

```python
    "prefs_retracted: field names the user withdrew ('actually, not New York').\n\n"
    + taxonomy.LOCATION_FORMAT
)
```

- [ ] **Step 6: Run tests to verify they pass**

Run: `cd apps/api && uv run pytest -q`
Expected: PASS, 246 passed

- [ ] **Step 7: Commit**

```bash
git add apps/api/lewis_api/agent/taxonomy.py apps/api/lewis_api/ingest/tagger.py apps/api/lewis_api/agent/classify.py apps/api/tests/agent/test_taxonomy.py
git commit -m "fix(tagger): constrain both location extractors to one shared format

locations is the only facet that is free text on both sides, so \`_verdict\`'s
case-folded equality has nothing keeping the two generators in agreement — the
golden fixture already contains region as both 'CA' and 'California'. Both
system prompts now state the same rule, from one imported constant."
```

---

## Task 2: Location fields required and validated

Two structural asymmetries, both losing data. `job_facet_schema()`'s `required` list omits all three location fields while `_SYSTEM` says "never guess", so omission is the only way for the model to express uncertainty. And `_clean` passes location straight through while coercing enums and filtering skills — so a non-string value does not raise in `_clean` (whose docstring promises cleaning precedes mutation) but at `commit()`, rolling back all 20 jobs in the batch.

**Files:**
- Modify: `apps/api/lewis_api/agent/taxonomy.py:192-200` (`job_facet_schema()` `required`)
- Modify: `apps/api/lewis_api/ingest/tagger.py:57-70` (`_clean`)
- Test: `apps/api/tests/ingest/test_tagger.py`

**Interfaces:**
- Consumes: `taxonomy.job_facet_schema()` from Task 1's module.
- Produces: `_clean(tag: dict) -> dict` where `out["location_city"]`, `out["location_region"]`, and `out["location_country"]` are each `str | None` — never a list, dict, or untrimmed string.

- [ ] **Step 1: Write the failing tests**

Append to `apps/api/tests/ingest/test_tagger.py`:

```python
def test_location_fields_are_required_by_the_schema():
    """Optional + nullable let the model omit the field entirely, and the
    system prompt's "never guess" pushes it to do exactly that. Required with
    an explicit null keeps "the posting didn't say" expressible without
    making omission the path of least resistance."""
    from lewis_api.agent import taxonomy

    schema = taxonomy.job_facet_schema()
    for field in ("location_city", "location_region", "location_country"):
        assert field in schema["required"], field
        assert schema["properties"][field]["type"] == ["string", "null"]


def test_clean_rejects_a_non_string_location_without_raising():
    """A list here used to survive `_clean` and fail at commit() instead,
    rolling back all 20 jobs in the batch. `_clean`'s docstring promises
    cleaning happens before any job is mutated — this makes that true."""
    cleaned = tagger._clean(
        {
            "external_id": "1",
            "role_family": "backend_engineering",
            "seniority": "senior",
            "work_mode": "remote",
            "employment_type": "full_time",
            "skill_tags": [],
            "location_city": ["San Francisco"],
            "location_region": {"name": "CA"},
            "location_country": 42,
        }
    )
    assert cleaned["location_city"] is None
    assert cleaned["location_region"] is None
    assert cleaned["location_country"] is None


def test_clean_strips_whitespace_and_preserves_casing():
    """Casing is preserved deliberately: `_verdict` and the SQL prefilter both
    case-fold, so stored case only affects what the SPA renders."""
    cleaned = tagger._clean(
        {
            "external_id": "1",
            "role_family": "backend_engineering",
            "seniority": "senior",
            "work_mode": "remote",
            "employment_type": "full_time",
            "skill_tags": [],
            "location_city": "  San Francisco  ",
            "location_region": "California\n",
            "location_country": "   ",
        }
    )
    assert cleaned["location_city"] == "San Francisco"
    assert cleaned["location_region"] == "California"
    # Whitespace-only collapses to None rather than "" — "" is already an
    # UNKNOWN_SENTINEL, but None is the column's own absent value.
    assert cleaned["location_country"] is None
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd apps/api && uv run pytest tests/ingest/test_tagger.py -k "location" -v`
Expected: FAIL — `assert 'location_city' in [...]` (requiredness) and `assert ['San Francisco'] is None` (validation)

- [ ] **Step 3: Make the schema require them**

In `apps/api/lewis_api/agent/taxonomy.py`, replace the `required` list in `job_facet_schema()`:

```python
        "required": [
            "external_id",
            "role_family",
            "seniority",
            "work_mode",
            "employment_type",
            "skill_tags",
            # Required, but still nullable. Optional+nullable let the model
            # drop the field silently, and 88.3% of real tagger output did
            # exactly that. An explicit null still means "the posting didn't
            # say"; it just has to be stated.
            "location_city",
            "location_region",
            "location_country",
        ],
```

- [ ] **Step 4: Validate them in `_clean`**

In `apps/api/lewis_api/ingest/tagger.py`, replace the location loop inside `_clean`:

```python
    for field in ("location_city", "location_region", "location_country"):
        out[field] = _clean_location(tag.get(field))
```

And add above `_clean`:

```python
def _clean_location(value) -> str | None:
    """Coerce one free-text location field to a trimmed string or None.

    The enum fields are coerced to "unknown" and skill_tags is filtered against
    the taxonomy; location had no equivalent, so a non-string survived `_clean`
    and failed at commit() instead — taking the whole batch's tags with it.
    Casing is left alone: both `matcher.score._verdict` and the SQL prefilter
    case-fold, so it only affects display.
    """
    if not isinstance(value, str):
        return None
    return value.strip() or None
```

- [ ] **Step 5: Run tests to verify they pass**

Run: `cd apps/api && uv run pytest -q`
Expected: PASS, 249 passed

- [ ] **Step 6: Commit**

```bash
git add apps/api/lewis_api/agent/taxonomy.py apps/api/lewis_api/ingest/tagger.py apps/api/tests/ingest/test_tagger.py
git commit -m "fix(tagger): require and validate the location facets

location was the one facet the model could omit — not in the schema's
required list, and passed through _clean with no type check while enums were
coerced and skills filtered. 88.3% of real tagger output had a null city as a
result, and a non-string value failed at commit() rather than in _clean,
rolling back all 20 jobs in the batch."
```

---

## Task 3: Show the tagger the data it is asked to extract

`_SPARSE_FIELDS` requests `comp_min`, `comp_max`, `years_min`, `years_max`, and `visa_sponsorship`, and `job_facet_schema()` declares all five — but `build_batch_prompt` sends only `external_id`, `title`, `location`, and a 600-character description slice. `compensation_raw` appears nowhere in `tagger.py`, while the Ashby fetcher explicitly requests `?includeCompensation=true` and stores `comp.summary`. `facets` is `{}` on 60 of 60 fixture jobs.

**Files:**
- Modify: `apps/api/lewis_api/ingest/tagger.py:44-54` (`build_batch_prompt`)
- Test: `apps/api/tests/ingest/test_tagger.py`

**Interfaces:**
- Consumes: `Job.compensation_raw` (`models.py:131`), `Job.description` (capped at 8,000 by Task 4).
- Produces: `build_batch_prompt(jobs: list[Job]) -> tuple[str, str]` — unchanged signature; the user string's JSON payload now carries a `compensation` key per job and an untruncated `description`.

- [ ] **Step 1: Write the failing test**

Append to `apps/api/tests/ingest/test_tagger.py`:

```python
def test_prompt_carries_compensation_and_the_full_description():
    """The schema asks for comp_min/comp_max/years/visa, but the prompt never
    included compensation_raw — so facets came back {} on 60/60 real jobs.
    The 600-char slice compounded it: comp and visa language sits late in a
    posting."""
    import json

    from lewis_api.db.models import Job

    job = Job(
        external_id="1",
        url="https://x.com/a/1",
        title="Staff Engineer",
        location_raw="San Francisco, CA",
        compensation_raw="$180,000 - $240,000 USD",
        description="A" * 700 + "VISA SPONSORSHIP AVAILABLE",
    )
    _system, user = tagger.build_batch_prompt([job])
    payload = json.loads(user.split("Jobs:\n", 1)[1])

    assert payload[0]["compensation"] == "$180,000 - $240,000 USD"
    assert payload[0]["description"].endswith("VISA SPONSORSHIP AVAILABLE")
    assert len(payload[0]["description"]) == 726
```

- [ ] **Step 2: Run test to verify it fails**

Run: `cd apps/api && uv run pytest tests/ingest/test_tagger.py::test_prompt_carries_compensation_and_the_full_description -v`
Expected: FAIL with `KeyError: 'compensation'`

- [ ] **Step 3: Add compensation and drop the slice**

In `apps/api/lewis_api/ingest/tagger.py`, replace `build_batch_prompt`:

```python
def build_batch_prompt(jobs: list[Job]) -> tuple[str, str]:
    """Project a batch of jobs into the tagger's input payload.

    `compensation` is here because the schema asks for comp_min/comp_max and
    the Ashby fetcher pays to request it (`?includeCompensation=true`) — it was
    fetched, stored, and then never shown to the model, which is why `facets`
    came back empty on every job.

    `description` is not truncated here. The fetchers already cap it at 8,000
    characters on the way in, and comp, visa, and years-of-experience language
    usually appears late in a posting, so a second slice here just hides the
    fields the schema is asking for.
    """
    compact = [
        {
            "external_id": j.external_id,
            "title": j.title,
            "location": j.location_raw,
            "compensation": j.compensation_raw,
            "description": j.description or "",
        }
        for j in jobs
    ]
    return _SYSTEM, "Jobs:\n" + json.dumps(compact)
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `cd apps/api && uv run pytest -q`
Expected: PASS, 250 passed

- [ ] **Step 5: Commit**

```bash
git add apps/api/lewis_api/ingest/tagger.py apps/api/tests/ingest/test_tagger.py
git commit -m "fix(tagger): show it the compensation and the whole description

The schema asks for comp_min/comp_max/years/visa and the Ashby fetcher pays to
request compensation, but build_batch_prompt never sent it — facets was {} on
60/60 fixture jobs. The 600-char description slice hid the same fields for
Greenhouse boards, where comp only exists in description text."
```

---

## Task 4: Raise the description caps to 8,000

Truncation happens three times: the fetchers cap at 2,000 before storing, `posting_to_row` caps at 4,000 (a no-op behind them), and Task 3 just removed the 600 in the prompt. Raising only the prompt gets 2,000 characters, not the posting. 8,000 rather than unbounded bounds both the DB row and a batch's token budget — roughly 2,000 tokens per job, so a 20-job batch stays near 40K against Haiku 4.5's 200K window.

**Files:**
- Modify: `apps/api/lewis_api/agent/sources/greenhouse.py` (the `[:2000]` slice)
- Modify: `apps/api/lewis_api/agent/sources/ashby.py` (the `[:2000]` slice)
- Modify: `apps/api/lewis_api/jobs_db/normalize.py:16` (the `[:4000]` slice)
- Test: `apps/api/tests/jobs_db/test_normalize.py` (create if absent)

**Interfaces:**
- Consumes: nothing.
- Produces: `normalize.DESCRIPTION_CAP: int = 8000`, imported by both fetchers so the three call sites cannot drift.

- [ ] **Step 1: Write the failing test**

Create `apps/api/tests/jobs_db/test_normalize.py`:

```python
import logging

from lewis_api.jobs_db.normalize import DESCRIPTION_CAP, posting_to_row


def _posting(description: str) -> dict:
    return {
        "source": "greenhouse",
        "external_id": "1",
        "url": "https://boards.greenhouse.io/acme/jobs/1",
        "title": "Staff Engineer",
        "location": "San Francisco, CA",
        "description": description,
    }


def test_description_cap_is_8000():
    assert DESCRIPTION_CAP == 8000


def test_a_short_description_is_stored_whole():
    row = posting_to_row(_posting("A" * 5000), company_id=None)
    assert len(row["description"]) == 5000


def test_an_overlong_description_is_capped_and_logged(caplog):
    """Truncation must be visible. A silently clipped posting looks exactly
    like a short one, and the fields the tagger needs (comp, visa, years) sit
    at the end."""
    with caplog.at_level(logging.WARNING, logger="lewis_api.jobs_db.normalize"):
        row = posting_to_row(_posting("A" * 9000), company_id=None)
    assert len(row["description"]) == DESCRIPTION_CAP
    assert "truncated" in caplog.text
    assert "https://boards.greenhouse.io/acme/jobs/1" in caplog.text
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd apps/api && uv run pytest tests/jobs_db/test_normalize.py -v`
Expected: FAIL with `ImportError: cannot import name 'DESCRIPTION_CAP'`

- [ ] **Step 3: Add the cap and the log line**

Replace `apps/api/lewis_api/jobs_db/normalize.py` entirely:

```python
import logging

from lewis_api.agent.normalize import job_key

logger = logging.getLogger(__name__)

# Descriptions are the tagger's only source for compensation, visa status, and
# years-of-experience on Greenhouse boards, which don't expose them as fields.
# Capped rather than unbounded so one pathological posting can't blow up both a
# DB row and a batch's token budget: 8,000 chars is roughly 2,000 tokens, so a
# 20-job batch stays near 40K against Haiku 4.5's 200K window.
DESCRIPTION_CAP = 8000


def posting_to_row(job: dict, company_id) -> dict:
    """Map a board posting (agent.state.Job shape) onto a `jobs` row.

    Facet columns are left unset — tagging is a separate pass.
    """
    description = job.get("description") or ""
    if len(description) > DESCRIPTION_CAP:
        logger.warning(
            "description truncated to %d chars (was %d): %s",
            DESCRIPTION_CAP,
            len(description),
            job_key(job),
        )
        description = description[:DESCRIPTION_CAP]
    return {
        "company_id": company_id,
        "source": job["source"],
        "external_id": job["external_id"],
        "url": job_key(job),
        "title": job.get("title", ""),
        "location_raw": job.get("location"),
        "description": description,
        "posted_at": job.get("posted_at"),
        "compensation_raw": job.get("compensation"),
    }
```

- [ ] **Step 4: Raise the fetcher caps**

In `apps/api/lewis_api/agent/sources/greenhouse.py`, add the import and replace the description line:

```python
from lewis_api.jobs_db.normalize import DESCRIPTION_CAP
```

```python
                description=_strip_html(item.get("content"))[:DESCRIPTION_CAP],
```

In `apps/api/lewis_api/agent/sources/ashby.py`, the same:

```python
from lewis_api.jobs_db.normalize import DESCRIPTION_CAP
```

```python
                description=(item.get("descriptionPlain") or "")[:DESCRIPTION_CAP],
```

- [ ] **Step 5: Run tests to verify they pass**

Run: `cd apps/api && uv run pytest -q && uv run ruff check . && uv run black --check .`
Expected: PASS, 253 passed, ruff and black clean

- [ ] **Step 6: Commit**

```bash
git add apps/api/lewis_api/jobs_db/normalize.py apps/api/lewis_api/agent/sources/greenhouse.py apps/api/lewis_api/agent/sources/ashby.py apps/api/tests/jobs_db/test_normalize.py
git commit -m "fix(ingest): raise the description cap to 8,000 chars, once

Truncation happened three times over — 2,000 in each fetcher, 4,000 in
posting_to_row, 600 in the tagger prompt — so raising only the prompt would
have bought 2,000 chars, not the posting. One shared DESCRIPTION_CAP, and a
log line when it binds so truncation stops being invisible."
```

---

## Task 5: `structured_batch` on the LLM interface

Message Batches are 50% off all tokens with results typically inside an hour. Tagging is a background job with no latency requirement, so this is the single largest cost lever available — it more than absorbs the ~10× rise in input tokens from full descriptions.

**Files:**
- Modify: `apps/api/lewis_api/agent/llm.py` (the `LLM` protocol and `AnthropicLLM`)
- Test: `apps/api/tests/agent/test_llm_batch.py` (create)

**Interfaces:**
- Consumes: `AsyncAnthropic` (already a constructor arg on `AnthropicLLM`).
- Produces:
  ```python
  async def structured_batch(
      self,
      requests: list[tuple[str, str, str]],   # (custom_id, system, user)
      tool_name: str,
      schema: dict,
      *,
      poll_seconds: int = 30,
      timeout_seconds: int = 86_400,
  ) -> dict[str, dict]
  ```
  Returns `{custom_id: tool_input_dict}` for succeeded results only. Failed, expired, and canceled results are omitted — the caller treats a missing key as "leave this batch stale and retry next run."

- [ ] **Step 1: Write the failing test**

Create `apps/api/tests/agent/test_llm_batch.py`:

```python
"""`structured_batch` against a fake Anthropic batches client.

No network, no cost. The shapes mirror the SDK: `.create()` returns an object
with an `id`, `.retrieve()` reports `processing_status`, and `.results()` is an
async iterator of per-request results keyed by `custom_id`.
"""

from types import SimpleNamespace

import pytest

from lewis_api.agent.llm import AnthropicLLM

SCHEMA = {"type": "object", "properties": {"tags": {"type": "array"}}}


class _FakeResults:
    def __init__(self, results):
        self._results = results

    def __aiter__(self):
        async def gen():
            for r in self._results:
                yield r

        return gen()


class _FakeBatches:
    """Reports `in_progress` once, then `ended` — so the poll loop is exercised."""

    def __init__(self, results):
        self._results = results
        self.retrieve_calls = 0
        self.submitted = None

    async def create(self, requests):
        self.submitted = requests
        return SimpleNamespace(id="msgbatch_1")

    async def retrieve(self, batch_id):
        self.retrieve_calls += 1
        status = "in_progress" if self.retrieve_calls == 1 else "ended"
        return SimpleNamespace(id=batch_id, processing_status=status)

    async def results(self, batch_id):
        # Coroutine, matching the real AsyncBatches.results: callers await it
        # to get the async iterator. A non-async fake here would let broken
        # production code pass its tests.
        return _FakeResults(self._results)


def _succeeded(custom_id, tags):
    block = SimpleNamespace(type="tool_use", input={"tags": tags})
    message = SimpleNamespace(
        content=[block], usage=SimpleNamespace(input_tokens=10, output_tokens=5)
    )
    return SimpleNamespace(
        custom_id=custom_id,
        result=SimpleNamespace(type="succeeded", message=message),
    )


def _errored(custom_id):
    return SimpleNamespace(
        custom_id=custom_id,
        result=SimpleNamespace(type="errored", message=None),
    )


def _llm(results):
    batches = _FakeBatches(results)
    client = SimpleNamespace(messages=SimpleNamespace(batches=batches))
    llm = AnthropicLLM(client=client, model="claude-haiku-4-5-20251001")
    return llm, batches


async def test_structured_batch_returns_succeeded_results_keyed_by_custom_id():
    llm, batches = _llm([_succeeded("b-0", [{"external_id": "1"}])])
    out = await llm.structured_batch(
        [("b-0", "sys", "user")], tool_name="tag_jobs", schema=SCHEMA, poll_seconds=0
    )
    assert out == {"b-0": {"tags": [{"external_id": "1"}]}}
    # One request submitted, carrying the custom_id and forcing the tool call.
    assert len(batches.submitted) == 1
    assert batches.submitted[0]["custom_id"] == "b-0"
    assert batches.submitted[0]["params"]["tool_choice"] == {
        "type": "tool",
        "name": "tag_jobs",
    }


async def test_structured_batch_polls_until_ended():
    llm, batches = _llm([_succeeded("b-0", [])])
    await llm.structured_batch(
        [("b-0", "sys", "user")], tool_name="tag_jobs", schema=SCHEMA, poll_seconds=0
    )
    assert batches.retrieve_calls == 2


async def test_structured_batch_omits_failed_results():
    """A dropped key is how the caller learns to leave those rows stale.
    Returning a partial or empty dict for them would tag jobs with nothing."""
    llm, _ = _llm([_succeeded("b-0", [{"external_id": "1"}]), _errored("b-1")])
    out = await llm.structured_batch(
        [("b-0", "s", "u"), ("b-1", "s", "u")],
        tool_name="tag_jobs",
        schema=SCHEMA,
        poll_seconds=0,
    )
    assert set(out) == {"b-0"}


async def test_structured_batch_gives_up_after_the_timeout():
    class _NeverEnds(_FakeBatches):
        async def retrieve(self, batch_id):
            self.retrieve_calls += 1
            return SimpleNamespace(id=batch_id, processing_status="in_progress")

    batches = _NeverEnds([])
    client = SimpleNamespace(messages=SimpleNamespace(batches=batches))
    llm = AnthropicLLM(client=client, model="claude-haiku-4-5-20251001")
    with pytest.raises(TimeoutError):
        await llm.structured_batch(
            [("b-0", "s", "u")],
            tool_name="tag_jobs",
            schema=SCHEMA,
            poll_seconds=0,
            timeout_seconds=0,
        )
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd apps/api && uv run pytest tests/agent/test_llm_batch.py -v`
Expected: FAIL with `AttributeError: 'AnthropicLLM' object has no attribute 'structured_batch'`

- [ ] **Step 3: Add it to the protocol**

In `apps/api/lewis_api/agent/llm.py`, extend the `LLM` protocol:

```python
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
```

- [ ] **Step 4: Implement it on `AnthropicLLM`**

Add these imports at the top of `apps/api/lewis_api/agent/llm.py`:

```python
import asyncio
import logging
import time
```

and after them:

```python
logger = logging.getLogger(__name__)
```

Then add the method to `AnthropicLLM`, after `structured`:

```python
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
```

- [ ] **Step 5: Run tests to verify they pass**

Run: `cd apps/api && uv run pytest -q`
Expected: PASS, 257 passed

- [ ] **Step 6: Commit**

```bash
git add apps/api/lewis_api/agent/llm.py apps/api/tests/agent/test_llm_batch.py
git commit -m "feat(llm): add structured_batch for the Message Batches API

50% off all tokens, results typically inside an hour. Tagging is a background
job with no latency requirement, which is what makes full descriptions
affordable. Succeeded results only — a missing custom_id is how the caller
learns to leave those rows stale for the next run."
```

---

## Task 6: `tag_untagged` submits one batch; report counts failures

`tag_untagged` currently blocks on one LLM call per batch. It moves to submit → poll → collect. The fail-open semantics are preserved exactly: a request that errors leaves its rows at their stale version. `IngestReport` gains a failure counter, because both existing failure paths `continue` after a `logger.warning` and the printed report cannot distinguish "tagged everything" from "tagged what didn't fail."

**Files:**
- Modify: `apps/api/lewis_api/ingest/tagger.py:148-213` (`tag_untagged`)
- Modify: `apps/api/lewis_api/ingest/pipeline.py:20-26` (`IngestReport`), `:61` (the `tag_untagged` call)
- Test: `apps/api/tests/ingest/test_tagger.py`, `apps/api/tests/ingest/test_pipeline.py`

**Interfaces:**
- Consumes: `llm.structured_batch(requests, tool_name, schema)` from Task 5.
- Produces:
  ```python
  async def tag_untagged(
      session, llm, *, batch_size: int = 20, limit: int | None = None
  ) -> tuple[int, int]      # (tagged, failed)
  ```
  **Signature change** — it returned a bare `int`. `IngestReport` gains `jobs_tag_failed: int = 0`.

- [ ] **Step 1: Update the existing test double**

The `FakeLLM` in `apps/api/tests/ingest/test_tagger.py` implements only `structured`. Add `structured_batch` beside it, keeping `structured` so no existing test breaks:

```python
    async def structured_batch(
        self, requests, tool_name, schema, *, poll_seconds=30, timeout_seconds=86_400
    ):
        self.calls += 1
        import json

        out = {}
        for custom_id, _system, user in requests:
            ids = [j["external_id"] for j in json.loads(user.split("Jobs:\n", 1)[1])]
            out[custom_id] = {
                "tags": [
                    {
                        "external_id": i,
                        "role_family": "backend_engineering",
                        "seniority": "senior",
                        "work_mode": "remote",
                        "employment_type": "full_time",
                        "skill_tags": ["go", "postgres"],
                        "location_city": "San Francisco",
                        "location_region": "California",
                        "location_country": "United States",
                        "comp_min": 180000,
                    }
                    for i in ids
                ]
            }
        return out
```

- [ ] **Step 2: Write the failing tests**

Append to `apps/api/tests/ingest/test_tagger.py`:

```python
async def test_tag_untagged_returns_tagged_and_failed_counts(db_session):
    """The report couldn't tell "tagged everything" from "tagged what didn't
    fail" — the corpus sat at 46.6% with no way to know which."""
    await _seed_jobs(db_session, 3)
    tagged, failed = await tagger.tag_untagged(db_session, FakeLLM(), batch_size=20)
    assert (tagged, failed) == (3, 0)


async def test_tag_untagged_leaves_a_failed_batch_stale(db_session):
    """Fail-open, unchanged from the synchronous loop: a request that doesn't
    come back leaves its rows at their old version to retry next run."""

    class _HalfFails(FakeLLM):
        async def structured_batch(self, requests, tool_name, schema, **kw):
            full = await FakeLLM.structured_batch(
                self, requests, tool_name, schema, **kw
            )
            first = requests[0][0]
            return {k: v for k, v in full.items() if k != first}

    await _seed_jobs(db_session, 4)
    tagged, failed = await tagger.tag_untagged(db_session, _HalfFails(), batch_size=2)
    assert tagged == 2
    assert failed == 2

    jobs = list(await db_session.scalars(select(Job).order_by(Job.external_id)))
    versions = [j.taxonomy_version for j in jobs]
    assert versions.count(None) == 2
    assert versions.count(TAXONOMY_VERSION) == 2


async def test_tag_untagged_honors_limit(db_session):
    """The spend cap. Without it a run either tags everything pending or gets
    Ctrl-C'd; a full corpus run is real money."""
    await _seed_jobs(db_session, 5)
    tagged, _failed = await tagger.tag_untagged(
        db_session, FakeLLM(), batch_size=20, limit=2
    )
    assert tagged == 2
```

- [ ] **Step 3: Run tests to verify they fail**

Run: `cd apps/api && uv run pytest tests/ingest/test_tagger.py -k "tag_untagged_returns or stale or honors_limit" -v`
Expected: FAIL with `TypeError: cannot unpack non-sequence int`

- [ ] **Step 4: Rewrite `tag_untagged`**

In `apps/api/lewis_api/ingest/tagger.py`, replace the body from `tagged = 0` to the end of the function:

```python
    id_batches = _batch_pending_ids(pending, batch_size)
    jobs_by_batch: dict[str, list[Job]] = {}
    requests: list[tuple[str, str, str]] = []
    for index, id_batch in enumerate(id_batches):
        jobs = list(await session.scalars(select(Job).where(Job.id.in_(id_batch))))
        if not jobs:
            continue
        custom_id = f"batch-{index}"
        jobs_by_batch[custom_id] = jobs
        system, user = build_batch_prompt(jobs)
        requests.append((custom_id, system, user))

    try:
        results = await llm.structured_batch(
            requests, tool_name="tag_jobs", schema=schema
        )
    except Exception:
        # Fail open for the whole submission: nothing was written, so every
        # row keeps its stale version and retries on the next run.
        logger.warning("batch submission failed (%d requests)", len(requests))
        return 0, sum(len(j) for j in jobs_by_batch.values())

    tagged = failed = 0
    for custom_id, jobs in jobs_by_batch.items():
        result = results.get(custom_id)
        if result is None:
            # Errored, expired, or canceled. Leave the rows stale.
            failed += len(jobs)
            continue
        try:
            tagged += await apply_tags(session, jobs, result.get("tags", []))
        except Exception:
            # The commit itself can fail and poison the transaction for every
            # batch that follows. Roll back so the session comes out usable —
            # safe here because `jobs` was loaded for this batch alone and is
            # discarded immediately.
            await session.rollback()
            failed += len(jobs)
            logger.warning(
                "tagging batch failed: could not apply tags (%d jobs)",
                len(jobs),
                exc_info=True,
            )
    return tagged, failed
```

Then update the docstring's first line to:

```python
    """Tag every job whose taxonomy_version is stale. Returns (tagged, failed).

    Submitted as one Message Batch — half price, and tagging has no latency
    requirement. Fail-open is unchanged: a request that doesn't come back
    leaves its rows at their stale version to retry on the next run.
```

- [ ] **Step 5: Thread the counts through `IngestReport`**

In `apps/api/lewis_api/ingest/pipeline.py`, add the field:

```python
@dataclass
class IngestReport:
    boards_ok: int = 0
    boards_failed: int = 0
    jobs_upserted: int = 0
    jobs_closed: int = 0
    jobs_tagged: int = 0
    # Without this, `jobs_tagged` alone reads the same whether the run tagged
    # everything or only what didn't fail.
    jobs_tag_failed: int = 0
```

and update the call:

```python
    report.jobs_tagged, report.jobs_tag_failed = await tag_untagged(
        session, llm, batch_size=batch_size
    )
```

- [ ] **Step 6: Run tests to verify they pass**

Run: `cd apps/api && uv run pytest -q`
Expected: PASS, 260 passed

- [ ] **Step 7: Commit**

```bash
git add apps/api/lewis_api/ingest/tagger.py apps/api/lewis_api/ingest/pipeline.py apps/api/tests/ingest/
git commit -m "feat(tagger): tag through the Batches API and count failures

One Message Batch per run at half price, which is what makes full descriptions
affordable. Fail-open is unchanged — a request that doesn't come back leaves
its rows stale for the next run — but the count now surfaces: jobs_tagged
alone read the same whether a run tagged everything or only what didn't fail."
```

---

## Task 7: `--max-tag` spend cap

`tag_untagged` has accepted a `limit` since it was written, but `ingest_boards` never passed one and `seed_jobs.py` exposes no flag — so a run either tags everything pending or gets Ctrl-C'd mid-flight. This is the gate that makes the sample-then-commit verification in the spec possible.

**Files:**
- Modify: `apps/api/lewis_api/ingest/pipeline.py:29-36` (`ingest_boards` signature), `:61`
- Modify: `apps/api/scripts/seed_jobs.py`
- Test: `apps/api/tests/ingest/test_pipeline.py`

**Interfaces:**
- Consumes: `tag_untagged(..., limit=...)` from Task 6.
- Produces: `ingest_boards(session, entries, fetch_one, llm, *, batch_size: int = 20, max_tag: int | None = None) -> IngestReport`.

- [ ] **Step 1: Write the failing test**

Append to `apps/api/tests/ingest/test_pipeline.py`:

```python
async def test_max_tag_caps_what_one_run_tags(db_session, monkeypatch):
    """A full-corpus tagging run is real money. --max-tag is what lets a
    sample be tagged and its quality measured before the rest is committed."""
    seen = {}

    async def fake_tag_untagged(session, llm, *, batch_size=20, limit=None):
        seen["limit"] = limit
        return 0, 0

    monkeypatch.setattr(pipeline, "tag_untagged", fake_tag_untagged)
    await pipeline.ingest_boards(db_session, [], _fetch_nothing, object(), max_tag=200)
    assert seen["limit"] == 200
```

If `_fetch_nothing` does not already exist in that file, add it above:

```python
async def _fetch_nothing(entry):
    return []
```

- [ ] **Step 2: Run test to verify it fails**

Run: `cd apps/api && uv run pytest tests/ingest/test_pipeline.py::test_max_tag_caps_what_one_run_tags -v`
Expected: FAIL with `TypeError: ingest_boards() got an unexpected keyword argument 'max_tag'`

- [ ] **Step 3: Thread it through the pipeline**

In `apps/api/lewis_api/ingest/pipeline.py`:

```python
async def ingest_boards(
    session: AsyncSession,
    entries: list[SeedEntry],
    fetch_one,
    llm,
    *,
    batch_size: int = 20,
    max_tag: int | None = None,
) -> IngestReport:
```

and the call:

```python
    report.jobs_tagged, report.jobs_tag_failed = await tag_untagged(
        session, llm, batch_size=batch_size, limit=max_tag
    )
```

- [ ] **Step 4: Add the flag to the seed script**

In `apps/api/scripts/seed_jobs.py`, change `main`'s signature and the `ingest_boards` call:

```python
async def main(boards: int, dry_run: bool, max_tag: int | None) -> None:
```

```python
            report = await ingest_boards(session, entries, fetch_one, llm, max_tag=max_tag)
```

Add the argument and pass it:

```python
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
```

Update the module docstring's usage block:

```python
"""One-off corpus seed. Run once — this spends real API budget.

uv run python scripts/seed_jobs.py --boards 252
uv run python scripts/seed_jobs.py --dry-run          # fetch + upsert, no tagging
uv run python scripts/seed_jobs.py --max-tag 200      # tag a sample, then stop
"""
```

- [ ] **Step 5: Run tests to verify they pass**

Run: `cd apps/api && uv run pytest -q && uv run ruff check . && uv run black --check .`
Expected: PASS, 261 passed, ruff and black clean

- [ ] **Step 6: Commit**

```bash
git add apps/api/lewis_api/ingest/pipeline.py apps/api/scripts/seed_jobs.py apps/api/tests/ingest/test_pipeline.py
git commit -m "feat(ingest): add --max-tag so a run can be capped

tag_untagged has always accepted a limit; nothing passed one, so a run either
tagged everything pending or got Ctrl-C'd. This is the gate that lets a sample
be tagged and measured before the rest of the budget is committed."
```

---

## Task 8: Bump `TAXONOMY_VERSION` and regenerate the fixture

**This task does not run until the ops runbook below has completed through step 6.** `tests/test_fixture_corpus.py:21` asserts every fixture job's `taxonomy_version == taxonomy.TAXONOMY_VERSION`, and `scripts/dump_fixtures.py` reads from a real database — so the constant and the fixture must move together, and regenerating requires an already-re-tagged corpus. Bumping the constant before the re-tag turns CI red with no way to fix it.

**Files:**
- Modify: `apps/api/lewis_api/agent/taxonomy.py:14`
- Modify: `apps/api/tests/fixtures/tagged_jobs.json` (regenerated, never hand-edited)

**Interfaces:**
- Consumes: a re-tagged production corpus at `taxonomy_version = 2`.
- Produces: `taxonomy.TAXONOMY_VERSION == 2`.

- [ ] **Step 1: Bump the constant**

In `apps/api/lewis_api/agent/taxonomy.py`:

```python
TAXONOMY_VERSION = 2
```

- [ ] **Step 2: Run tests to verify the fixture test fails**

Run: `cd apps/api && uv run pytest tests/test_fixture_corpus.py -v`
Expected: FAIL — `assert 1 == 2`, confirming the fixture is the thing that must move with it

- [ ] **Step 3: Regenerate the fixture from the re-tagged corpus**

With `DATABASE_URL` pointing at the re-tagged database:

```bash
cd apps/api && uv run python scripts/dump_fixtures.py
```

Never hand-edit `taxonomy_version` in the JSON. The dumper's docstring is explicit that fixtures come from the real tagger — a hand-authored value drifts from what the tagger actually emits, which is the entire failure this fixture exists to catch.

- [ ] **Step 4: Verify the regenerated fixture proves the fixes worked**

```bash
cd apps/api && uv run python -c "
import json, collections
j = json.load(open('tests/fixtures/tagged_jobs.json'))
n = len(j)
for f in ['location_city','location_region','location_country','work_mode']:
    miss = sum(1 for x in j if x.get(f) in (None,'','unknown'))
    print(f'{f:18} missing {miss:3}/{n} ({miss/n:5.1%})')
sk = sum(1 for x in j if not x.get('skill_tags'))
print(f'{\"skill_tags\":18} empty   {sk:3}/{n} ({sk/n:5.1%})')
fc = collections.Counter(k for x in j for k in (x.get('facets') or {}))
print('facets keys:', dict(fc) or 'ALL EMPTY')
print('regions:', sorted({x['location_region'] for x in j if x.get('location_region')}))
"
```

Compare against the pre-fix baseline: `location_city` 88.3%, `location_region` 95.0%, `location_country` 81.7%, `work_mode` 43.3%, `skill_tags` 75.0%, `facets` 100% empty. Regions must read `California`, not `CA`. If `facets` is still `ALL EMPTY`, Task 3 did not take effect — stop and investigate before merging.

- [ ] **Step 5: Run the full suite**

Run: `cd apps/api && uv run pytest -q && uv run ruff check . && uv run black --check .`
Expected: PASS, ruff and black clean

- [ ] **Step 6: Commit**

```bash
git add apps/api/lewis_api/agent/taxonomy.py apps/api/tests/fixtures/tagged_jobs.json
git commit -m "feat(taxonomy): bump to version 2 and regenerate the golden fixture

The tagger now emits compensation, populated locations in a canonical format,
and richer skill_tags, so facets tagged under version 1 must not be matched
against the new taxonomy. fetch_candidates gates on == TAXONOMY_VERSION, so
this is what makes the re-tagged corpus visible.

Fixture regenerated from the re-tagged corpus via dump_fixtures.py, never
hand-edited — its whole purpose is to reflect what the real tagger emits."
```

---

## Ops Runbook

Tasks 1–7 ship as one PR with `TAXONOMY_VERSION` still at 1, so CI stays green. Then these steps run against the **Railway production database**, with Task 8 landing as a second PR at the end.

Run every command from `apps/api` with `DATABASE_URL` pointing at Railway and `ANTHROPIC_API_KEY` set. Steps 1–3 cost nothing.

**1. Re-fetch every board at the new 8,000-char cap — free, no tagging.**

162 of the 252 seed companies have never been fetched at all; the original run used `--boards 90`.

```bash
cd apps/api && uv run python scripts/seed_jobs.py --boards 252 --dry-run
```

Check the printed report for `BOARDS FAILED TO FETCH`. Dead tokens accumulate — if the count is high, re-validate with `uv run python scripts/validate_seed_companies.py` before continuing.

Note for step 5: `upsert_jobs` refreshes `title`, `location_raw`, and `description` on conflict, but **not** `compensation_raw` — a job already in the database keeps whatever compensation it was first fetched with. If `no_facets` is still non-trivial after step 5, this re-fetch is not the explanation; don't assume comp was refreshed just because the row was.

**2. Measure what a real batch costs, before spending anything.**

```bash
cd apps/api && uv run python -c "
import anthropic, asyncio, json
from sqlalchemy import select
from lewis_api.db.base import async_session_maker
from lewis_api.db.models import Job
from lewis_api.agent import taxonomy
from lewis_api.ingest.tagger import build_batch_prompt

async def main():
    async with async_session_maker() as s:
        jobs = list(await s.scalars(select(Job).limit(20)))
    system, user = build_batch_prompt(jobs)
    schema = {
        'type': 'object',
        'properties': {'tags': {'type': 'array', 'items': taxonomy.job_facet_schema()}},
        'required': ['tags'],
    }
    r = anthropic.Anthropic().messages.count_tokens(
        model='claude-haiku-4-5-20251001',
        system=system,
        messages=[{'role':'user','content':user}],
        tools=[{'name': 'tag_jobs', 'description': 'tag_jobs', 'input_schema': schema}],
    )
    print('input tokens for 20 jobs:', r.input_tokens)
    print('est. batches for 15,500 jobs:', 15500//20)
asyncio.run(main())
"
```

`tools=` matters here: the ~2,490-char tool schema is repeated in all 775 requests, and omitting it from the probe undercounts the real input by roughly 2%. It must match the schema `tag_untagged` actually builds.

At $1/M input and 50% batch discount, `input_tokens × 775 × $0.0000005` is the **input half only** — output tokens are extra and are not covered by this formula. If the input half alone lands far above ~$15 total, stop and reconsider the 8,000-char cap before proceeding.

**3. Confirm the app still works on the old corpus.** `TAXONOMY_VERSION` is still 1 and nothing has been re-tagged, so search should behave exactly as before. This is the last checkpoint before the outage window opens.

**4. Tag a 200-job sample.** From a local branch with Task 8's version bump applied but *not* committed:

```bash
cd apps/api && uv run python scripts/seed_jobs.py --boards 0 --max-tag 200
```

**5. Measure the sample against the baseline.**

```bash
cd apps/api && uv run python -c "
import asyncio
from sqlalchemy import text
from lewis_api.db.base import async_session_maker

async def main():
    async with async_session_maker() as s:
        r = (await s.execute(text('''
            SELECT count(*) AS n,
                   count(*) FILTER (WHERE location_city IS NULL) AS no_city,
                   count(*) FILTER (WHERE location_country IS NULL) AS no_country,
                   count(*) FILTER (WHERE work_mode = 'unknown') AS no_mode,
                   count(*) FILTER (WHERE skill_tags = '{}') AS no_skills,
                   count(*) FILTER (WHERE facets = '{}') AS no_facets
            FROM jobs WHERE taxonomy_version = 2
        '''))).one()
        print(r)
asyncio.run(main())
"
```

Baseline to beat: 88.3% no city, 81.7% no country, 43.3% unknown work_mode, 75% no skills, **100% no facets**. `no_facets` is the sharpest signal — it was 100% purely because compensation never reached the prompt, so if it has not moved, Task 3 is not doing what it should. Do not proceed until it has.

`work_mode` has **no direct fix in this branch** — nothing here adds it to the prompt payload the way Task 3 did for compensation. It can only improve indirectly, via the fuller description now reaching the model (Task 4). Expect a smaller movement on `no_mode` than on the other four columns; that alone is not grounds to abort the run.

**6. Tag the rest.** This is the outage window — search returns nothing from here until step 7 deploys.

**The local, uncommitted `TAXONOMY_VERSION = 2` edit from step 4 must still be in place for this step.** If you're running from a clean checkout the constant reads `1`: `tag_untagged` will still match every never-tagged row (its `WHERE` clause is `taxonomy_version IS NULL OR < TAXONOMY_VERSION`), tag them, and stamp them `taxonomy_version = 1`. Task 8 then bumps the constant to `2`, which immediately invalidates every one of those rows again — the entire remaining budget gets spent a second time re-tagging jobs that were already tagged once this session.

Run this repeatedly, not as the single uncapped call an earlier draft of this runbook had:

```bash
cd apps/api && uv run python scripts/seed_jobs.py --boards 0 --max-tag 4000
```

Repeat this exact command until a run's printed report shows `jobs_tagged=0` — that's the signal nothing pending is left.

Why chunked rather than one uncapped call:
- One submission for the full ~15,500-job corpus is roughly 775 requests at ~140 MB, against the Batches API's 256 MB per-submission ceiling, and holds on the order of 250 MB resident while it's built — headroom that's better not spent in one shot.
- `tag_untagged` is idempotent (it only ever selects stale rows), so the loop needs no bookkeeping between iterations — a `--max-tag 200` run earlier only sampled 200 jobs and never built or submitted anything close to the full 775-request payload, so it did not exercise this size risk and should not be read as having mitigated it.
- Chunking bounds the blast radius of a single polling failure to one chunk's worth of spend instead of the whole run.

Each run logs a `submitted batch msgbatch_...` line at INFO — record that id for every chunk. If a run fails after a long wait, the failure may have happened during polling or result collection, *after* the batch was already submitted and billed; `structured_batch`'s docstring and the batch-processing-failure log line both say this explicitly. In that case, don't just rerun the same `--max-tag 4000` call — that resubmits and pays a second time for jobs that may already be tagged. Instead, look up the recorded `msgbatch_...` id (e.g. via the Anthropic console or `client.messages.batches.retrieve`) to see whether it actually completed before deciding whether a rerun is needed.

**7. Land Task 8.** Regenerate the fixture, verify, commit, open the PR, merge, and let Railway deploy. Search comes back as the deploy completes.

**8. Update `status.md`** — corpus size, tagged percentage, budget remaining, and the measured NULL rates replacing the ones this plan quotes.

---

## Self-Review

**Spec coverage:** A → Tasks 2 and 3. B → Task 1. C → Task 4. D → Tasks 5 and 6. E → Task 8. F → Task 8 step 4 and runbook steps 2, 5. G (cost) → runbook step 2. Sequencing → runbook. No spec section is unimplemented.

**Type consistency:** `tag_untagged` returns `tuple[int, int]` in Task 6 and is unpacked that way in `pipeline.py` and in every test. `structured_batch`'s signature is identical in the Task 5 protocol, the Task 5 implementation, and the Task 6 test double. `DESCRIPTION_CAP` is defined once in `normalize.py` and imported by both fetchers. `LOCATION_FORMAT` is defined in `taxonomy.py` and imported by both prompts.

**Known deviation from the spec:** the spec implies the version bump ships with the tagger fixes. It cannot — `test_fixture_corpus.py` asserts fixture and constant agree, and the fixture can only be regenerated from an already-re-tagged database. Split into two PRs with the runbook between them.
