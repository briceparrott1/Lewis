from datetime import UTC, datetime

from sqlalchemy import select

from lewis_api.agent.taxonomy import TAXONOMY_VERSION
from lewis_api.db.models import Company, Job
from lewis_api.ingest import tagger


class FakeLLM:
    """Returns one facet payload per job in the batch, echoing external_id."""

    def __init__(self):
        self.calls = 0

    async def structured_batch(
        self, requests, tool_name, schema, *, poll_seconds=30, timeout_seconds=86_400
    ):
        self.calls += 1
        self.last_requests = requests  # for asserting how many requests were sent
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


async def _seed_jobs(db_session, n: int, *, company_name: str = "Acme"):
    company = Company(
        name=company_name,
        source="greenhouse",
        board_token=company_name.lower(),
        industry="devtools",
    )
    db_session.add(company)
    await db_session.flush()
    now = datetime.now(UTC)
    jobs = []
    for i in range(n):
        job = Job(
            company_id=company.id,
            source="greenhouse",
            external_id=str(i),
            url=f"https://x.com/{company_name}/{i}",
            title="Backend Engineer",
            description="Go.",
            first_seen_at=now,
            last_seen_at=now,
        )
        db_session.add(job)
        jobs.append(job)
    await db_session.commit()
    return jobs


async def test_tag_untagged_writes_facets_and_version(db_session):
    await _seed_jobs(db_session, 3)
    tagged, _failed = await tagger.tag_untagged(db_session, FakeLLM(), batch_size=20)
    assert tagged == 3

    jobs = (await db_session.scalars(select(Job))).all()
    for job in jobs:
        assert job.role_family == "backend_engineering"
        assert job.skill_tags == ["go", "postgres"]
        assert job.facets["comp_min"] == 180000
        assert job.taxonomy_version == TAXONOMY_VERSION
        assert job.tagged_at is not None


async def test_tag_untagged_batches_by_batch_size(db_session):
    await _seed_jobs(db_session, 5)
    llm = FakeLLM()
    await tagger.tag_untagged(db_session, llm, batch_size=2)
    assert llm.calls == 1  # one Message Batch submission
    assert len(llm.last_requests) == 3  # 2 + 2 + 1 jobs per request


async def test_already_tagged_jobs_are_skipped(db_session):
    await _seed_jobs(db_session, 2)
    await tagger.tag_untagged(db_session, FakeLLM(), batch_size=20)
    llm = FakeLLM()
    assert await tagger.tag_untagged(db_session, llm, batch_size=20) == (0, 0)
    assert llm.calls == 0  # nothing pending, zero LLM interaction


async def test_out_of_vocabulary_values_are_rejected_not_written(db_session):
    await _seed_jobs(db_session, 1)

    class BadLLM:
        async def structured(self, system, user, tool_name, schema):
            return {
                "tags": [
                    {
                        "external_id": "0",
                        "role_family": "wizardry",  # not in the taxonomy
                        "seniority": "senior",
                        "work_mode": "remote",
                        "employment_type": "full_time",
                        "skill_tags": ["go", "telepathy"],
                    }
                ]
            }

        async def structured_batch(self, requests, tool_name, schema, **kw):
            return {
                custom_id: await self.structured(system, user, tool_name, schema)
                for custom_id, system, user in requests
            }

    await tagger.tag_untagged(db_session, BadLLM(), batch_size=20)
    job = (await db_session.scalars(select(Job))).one()
    assert job.role_family == "unknown"
    assert job.skill_tags == ["go"]  # unknown skill dropped


async def test_apply_tags_scoped_to_batch_ignores_cross_company_external_id_clash(
    db_session,
):
    """external_id is only unique per board. Two companies can each post a job
    with external_id "1" — a tag produced for one must never land on the
    other, even though a naive external_id lookup would find both."""
    now = datetime.now(UTC)

    def _job(company, external_id):
        return Job(
            company_id=company.id,
            source="greenhouse",
            external_id=external_id,
            url=f"https://x.com/{company.name}/{external_id}",
            title="Backend Engineer",
            description="Go.",
            first_seen_at=now,
            last_seen_at=now,
        )

    company_a = Company(
        name="Acme", source="greenhouse", board_token="acme", industry="devtools"
    )
    company_b = Company(
        name="Globex", source="greenhouse", board_token="globex", industry="devtools"
    )
    db_session.add_all([company_a, company_b])
    await db_session.flush()
    job_a = _job(company_a, "1")
    job_b = _job(company_b, "1")
    db_session.add_all([job_a, job_b])
    await db_session.commit()

    tags = [
        {
            "external_id": "1",
            "role_family": "backend_engineering",
            "seniority": "senior",
            "work_mode": "remote",
            "employment_type": "full_time",
            "skill_tags": ["go"],
        }
    ]

    count = await tagger.apply_tags(db_session, [job_a], tags)
    assert count == 1

    await db_session.refresh(job_a)
    await db_session.refresh(job_b)
    assert job_a.role_family == "backend_engineering"
    assert job_a.taxonomy_version == TAXONOMY_VERSION
    assert job_b.role_family is None
    assert job_b.taxonomy_version is None


async def test_malformed_skill_tags_shape_does_not_abort_later_batches(db_session):
    """Regression for an empirically observed bug: a non-list `skill_tags`
    (e.g. an int) made `_clean` raise TypeError, which propagated out of the
    unguarded `apply_tags` call and aborted every batch after it — 4 jobs
    across 2 batches of 2, first batch malformed, left all 4 untagged and
    only 1 LLM call made. `skill_tags` must degrade to [] instead, and even
    a batch that does raise must not stop the ones after it."""
    await _seed_jobs(db_session, 4)

    class PartiallyMalformedLLM:
        def __init__(self):
            self.calls = 0

        async def structured(self, system, user, tool_name, schema):
            self.calls += 1
            import json

            ids = [j["external_id"] for j in json.loads(user.split("Jobs:\n", 1)[1])]
            bad_shape = self.calls == 1  # first batch only
            return {
                "tags": [
                    {
                        "external_id": i,
                        "role_family": "backend_engineering",
                        "seniority": "senior",
                        "work_mode": "remote",
                        "employment_type": "full_time",
                        "skill_tags": 999 if bad_shape else ["go"],
                    }
                    for i in ids
                ]
            }

        async def structured_batch(self, requests, tool_name, schema, **kw):
            return {
                custom_id: await self.structured(system, user, tool_name, schema)
                for custom_id, system, user in requests
            }

    llm = PartiallyMalformedLLM()
    tagged, _failed = await tagger.tag_untagged(db_session, llm, batch_size=2)

    assert llm.calls == 2
    assert tagged == 4

    jobs = (await db_session.scalars(select(Job).order_by(Job.external_id))).all()
    assert [j.taxonomy_version for j in jobs] == [TAXONOMY_VERSION] * 4
    # The malformed batch's jobs (external_id "0", "1") degrade to no skills
    # rather than crash; the well-formed batch's jobs get their real skills.
    assert jobs[0].skill_tags == []
    assert jobs[1].skill_tags == []
    assert jobs[2].skill_tags == ["go"]
    assert jobs[3].skill_tags == ["go"]


async def test_apply_tags_exception_does_not_abort_later_batches(db_session):
    """Even a batch whose tag data raises for a reason `_clean` doesn't
    specifically guard against (here: an unhashable `role_family`) must not
    prevent later batches from being tagged, and must not leave partial,
    uncommitted mutations to leak into the next batch's commit."""
    await _seed_jobs(db_session, 4)

    class FirstBatchRaisesLLM:
        def __init__(self):
            self.calls = 0

        async def structured(self, system, user, tool_name, schema):
            self.calls += 1
            import json

            ids = [j["external_id"] for j in json.loads(user.split("Jobs:\n", 1)[1])]
            if self.calls == 1:
                role_family = ["not", "hashable"]  # crashes `value in allowed`
            else:
                role_family = "backend_engineering"
            return {
                "tags": [
                    {
                        "external_id": i,
                        "role_family": role_family,
                        "seniority": "senior",
                        "work_mode": "remote",
                        "employment_type": "full_time",
                        "skill_tags": ["go"],
                    }
                    for i in ids
                ]
            }

        async def structured_batch(self, requests, tool_name, schema, **kw):
            return {
                custom_id: await self.structured(system, user, tool_name, schema)
                for custom_id, system, user in requests
            }

    llm = FirstBatchRaisesLLM()
    tagged, _failed = await tagger.tag_untagged(db_session, llm, batch_size=2)

    assert llm.calls == 2
    assert tagged == 2  # only the second batch's 2 jobs

    jobs = (await db_session.scalars(select(Job).order_by(Job.external_id))).all()
    assert jobs[0].taxonomy_version is None
    assert jobs[1].taxonomy_version is None
    assert jobs[2].taxonomy_version == TAXONOMY_VERSION
    assert jobs[3].taxonomy_version == TAXONOMY_VERSION


async def test_same_external_id_across_companies_is_split_across_batches(db_session):
    """Two companies each posting under external_id "1" must not collide
    within a single LLM call — `tag_untagged` must partition them into
    separate batches so both get tagged correctly on the same run, rather
    than being dropped as ambiguous and retried (and re-billed) forever."""
    now = datetime.now(UTC)
    company_a = Company(
        name="Acme", source="greenhouse", board_token="acme", industry="devtools"
    )
    company_b = Company(
        name="Globex", source="greenhouse", board_token="globex", industry="devtools"
    )
    db_session.add_all([company_a, company_b])
    await db_session.flush()
    job_a = Job(
        company_id=company_a.id,
        source="greenhouse",
        external_id="1",
        url="https://x.com/acme/1",
        title="Backend Engineer",
        description="Go.",
        first_seen_at=now,
        last_seen_at=now,
    )
    job_b = Job(
        company_id=company_b.id,
        source="greenhouse",
        external_id="1",
        url="https://x.com/globex/1",
        title="Backend Engineer",
        description="Go.",
        first_seen_at=now,
        last_seen_at=now,
    )
    db_session.add_all([job_a, job_b])
    await db_session.commit()

    llm = FakeLLM()
    tagged, _failed = await tagger.tag_untagged(db_session, llm, batch_size=20)

    assert len(llm.last_requests) == 2  # partitioned, not sent together
    assert tagged == 2

    await db_session.refresh(job_a)
    await db_session.refresh(job_b)
    assert job_a.taxonomy_version == TAXONOMY_VERSION
    assert job_a.role_family == "backend_engineering"
    assert job_b.taxonomy_version == TAXONOMY_VERSION
    assert job_b.role_family == "backend_engineering"


async def test_db_error_in_one_batch_does_not_drop_or_poison_the_next(db_session):
    """A genuine Postgres error partway through a run (not just a bad LLM
    payload) must not silently swallow a later, perfectly good batch, and
    must not leave the session unusable afterwards — Task 5's pipeline keeps
    querying this same session once tag_untagged returns.

    Forces a real DB error inside the first batch's own `try` by having the
    LLM's first response also stage a `Job` insert that violates the `url`
    UNIQUE constraint. (Staging it before `tag_untagged` starts doesn't
    work: SQLAlchemy's autoflush would trigger the same error on
    `tag_untagged`'s very first, unrelated query, before any batch — and
    any try/except — is even reached. Injecting it via the first LLM call
    instead lands it where a real mid-run DB failure would: the reload of
    that batch's `Job` rows autoflushes the staged insert, and the
    violation surfaces there, still inside the same `try` as `apply_tags`.)
    """
    seeded = await _seed_jobs(db_session, 4)  # batch_size=2 below -> 2 batches

    conflicting = Job(
        company_id=seeded[0].company_id,
        source="greenhouse",
        external_id="conflict",
        url=seeded[0].url,  # duplicates an existing unique url
        title="Duplicate",
        first_seen_at=datetime.now(UTC),
        last_seen_at=datetime.now(UTC),
    )

    class ConflictInjectingLLM:
        """Behaves like FakeLLM, but its first response also sneaks a
        UNIQUE-violating insert into the session — simulating some
        unrelated write landing in the same session right before the first
        batch's own `Job` reload, whose autoflush is where it actually
        surfaces."""

        def __init__(self):
            self.calls = 0

        async def structured(self, system, user, tool_name, schema):
            self.calls += 1
            import json

            if self.calls == 1:
                db_session.add(conflicting)
            ids = [j["external_id"] for j in json.loads(user.split("Jobs:\n", 1)[1])]
            return {
                "tags": [
                    {
                        "external_id": i,
                        "role_family": "backend_engineering",
                        "seniority": "senior",
                        "work_mode": "remote",
                        "employment_type": "full_time",
                        "skill_tags": ["go"],
                    }
                    for i in ids
                ]
            }

        async def structured_batch(self, requests, tool_name, schema, **kw):
            return {
                custom_id: await self.structured(system, user, tool_name, schema)
                for custom_id, system, user in requests
            }

    llm = ConflictInjectingLLM()
    tagged, _failed = await tagger.tag_untagged(db_session, llm, batch_size=2)

    assert llm.calls == 2  # both batches were sent to the LLM regardless
    assert tagged == 2  # only the batch whose commit didn't collide

    # The session must still be usable for a query after tag_untagged
    # returns, and exactly one batch's worth of jobs actually got tagged.
    jobs = (
        await db_session.scalars(select(Job).where(Job.external_id != "conflict"))
    ).all()
    assert len(jobs) == 4
    tagged_jobs = [j for j in jobs if j.taxonomy_version == TAXONOMY_VERSION]
    assert len(tagged_jobs) == 2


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


async def test_tag_untagged_counts_partial_batch_jobs_as_failed(db_session):
    """A request can come back SUCCEEDED but with tags for only some of its
    jobs — realistic with `max_tokens=8192` and full descriptions truncating
    the tool call's output. Those jobs must still be counted as failed and
    left stale, or `tagged + failed` silently undercounts `pending` — the
    exact "46.6% and no way to know which" problem this task exists to fix."""

    class _PartialTags(FakeLLM):
        async def structured_batch(self, requests, tool_name, schema, **kw):
            full = await FakeLLM.structured_batch(
                self, requests, tool_name, schema, **kw
            )
            # Drop the last job's tag from every request's response, as if
            # the model's output got cut off mid-list.
            return {
                custom_id: {"tags": result["tags"][:-1]}
                for custom_id, result in full.items()
            }

    await _seed_jobs(db_session, 3)
    tagged, failed = await tagger.tag_untagged(
        db_session, _PartialTags(), batch_size=20
    )

    assert tagged == 2
    assert failed == 1
    assert tagged + failed == 3  # every pending job accounted for

    jobs = list(await db_session.scalars(select(Job).order_by(Job.external_id)))
    versions = [j.taxonomy_version for j in jobs]
    assert versions.count(None) == 1  # the dropped job stays stale to retry
    assert versions.count(TAXONOMY_VERSION) == 2


async def test_tag_untagged_honors_limit(db_session):
    """The spend cap. Without it a run either tags everything pending or gets
    Ctrl-C'd; a full corpus run is real money."""
    await _seed_jobs(db_session, 5)
    tagged, _failed = await tagger.tag_untagged(
        db_session, FakeLLM(), batch_size=20, limit=2
    )
    assert tagged == 2
