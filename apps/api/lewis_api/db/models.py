import uuid
from datetime import datetime as _dt

from sqlalchemy import (
    ARRAY,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from lewis_api.db.base import Base


class User(Base):
    __tablename__ = "users"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    email: Mapped[str] = mapped_column(String, unique=True, nullable=False, index=True)
    password_hash: Mapped[str] = mapped_column(String, nullable=False)
    created_at: Mapped[_dt] = mapped_column(server_default=func.now())


class UserProfile(Base):
    __tablename__ = "user_profiles"

    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id"), primary_key=True
    )
    name: Mapped[str | None] = mapped_column(String, nullable=True)
    resume_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    raw_prefs_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    structured_prefs: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)
    experience: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)
    experience_extracted_at: Mapped[_dt | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class SavedJob(Base):
    __tablename__ = "saved_jobs"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id"), index=True, nullable=False
    )
    source: Mapped[str] = mapped_column(String, nullable=False)
    company: Mapped[str] = mapped_column(String, nullable=False)
    title: Mapped[str] = mapped_column(String, nullable=False)
    location: Mapped[str | None] = mapped_column(String, nullable=True)
    url: Mapped[str] = mapped_column(String, nullable=False)
    # Float, not Integer: matcher scores are fractional sums (see
    # agent/matcher/score.py), and rounding them at the DB would make a saved
    # job's score disagree with the one it was shown under.
    score: Mapped[float | None] = mapped_column(Float, nullable=True)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    raw: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)
    saved_at: Mapped[_dt] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class ServedJob(Base):
    __tablename__ = "served_jobs"

    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id"), primary_key=True, index=True
    )
    job_key: Mapped[str] = mapped_column(String, primary_key=True)
    source_id: Mapped[str | None] = mapped_column(String, nullable=True)
    served_at: Mapped[_dt] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    prefs_fingerprint: Mapped[str | None] = mapped_column(
        String, index=True, nullable=True
    )
    match_record: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)


class Company(Base):
    __tablename__ = "companies"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    name: Mapped[str] = mapped_column(String, nullable=False)
    source: Mapped[str] = mapped_column(String, nullable=False)
    board_token: Mapped[str] = mapped_column(String, nullable=False)
    industry: Mapped[str] = mapped_column(String, nullable=False, default="unknown")
    size: Mapped[str | None] = mapped_column(String, nullable=True)
    stage: Mapped[str | None] = mapped_column(String, nullable=True)
    last_seen_at: Mapped[_dt | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class Job(Base):
    __tablename__ = "jobs"

    # Created by hand in migration 781953e7bc0d — declared here so
    # `alembic revision --autogenerate` doesn't propose dropping it.
    __table_args__ = (
        Index("ix_jobs_skill_tags", "skill_tags", postgresql_using="gin"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    company_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("companies.id"), index=True, nullable=False
    )
    source: Mapped[str] = mapped_column(String, nullable=False)
    external_id: Mapped[str] = mapped_column(String, nullable=False)
    # Normalized URL — the dedup key, matching agent.normalize.job_key().
    url: Mapped[str] = mapped_column(String, unique=True, nullable=False)
    title: Mapped[str] = mapped_column(String, nullable=False)
    location_raw: Mapped[str | None] = mapped_column(String, nullable=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    posted_at: Mapped[str | None] = mapped_column(String, nullable=True)
    compensation_raw: Mapped[str | None] = mapped_column(String, nullable=True)

    role_family: Mapped[str | None] = mapped_column(String, index=True, nullable=True)
    seniority: Mapped[str | None] = mapped_column(String, index=True, nullable=True)
    work_mode: Mapped[str | None] = mapped_column(String, index=True, nullable=True)
    employment_type: Mapped[str | None] = mapped_column(String, nullable=True)
    location_city: Mapped[str | None] = mapped_column(String, index=True, nullable=True)
    location_region: Mapped[str | None] = mapped_column(String, nullable=True)
    location_country: Mapped[str | None] = mapped_column(String, nullable=True)
    skill_tags: Mapped[list[str]] = mapped_column(
        ARRAY(String), nullable=False, default=list
    )
    facets: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)

    taxonomy_version: Mapped[int | None] = mapped_column(
        Integer, index=True, nullable=True
    )
    tagged_at: Mapped[_dt | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    first_seen_at: Mapped[_dt] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    last_seen_at: Mapped[_dt] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    is_open: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
