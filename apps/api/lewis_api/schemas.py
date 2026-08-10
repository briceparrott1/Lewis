import uuid
from datetime import datetime

from pydantic import BaseModel, EmailStr


class SignupIn(BaseModel):
    email: EmailStr
    password: str


class LoginIn(BaseModel):
    email: EmailStr
    password: str


class UserOut(BaseModel):
    id: uuid.UUID
    email: str

    model_config = {"from_attributes": True}


class ProfileOut(BaseModel):
    name: str | None
    resume_text: str | None
    raw_prefs_text: str | None
    structured_prefs: dict

    model_config = {"from_attributes": True}


class NameIn(BaseModel):
    name: str


class PrefsIn(BaseModel):
    raw_prefs_text: str


class ChatIn(BaseModel):
    message: str
    conversation_id: str


class SavedJobIn(BaseModel):
    """What the SPA POSTs back from a chat result (see graph._for_client).

    `score` is a float: the deterministic matcher emits small, sometimes
    negative sums (9.5, -1.25), not the 0-100 integer the old LLM ranker did.
    """

    source: str
    company: str
    title: str
    location: str | None = None
    url: str
    score: float | None = None
    reason: str | None = None
    raw: dict = {}


class SavedJobOut(BaseModel):
    id: uuid.UUID
    source: str
    company: str
    title: str
    location: str | None
    url: str
    score: float | None
    reason: str | None
    saved_at: datetime

    model_config = {"from_attributes": True}
