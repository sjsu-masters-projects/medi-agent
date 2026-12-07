"""Strict patient inputs: no actor, patient, clinical snapshot or approval fields."""

from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator


class IntakeStart(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_message_id: UUID
    session_id: str = Field(min_length=1, max_length=128, pattern=r"^\S+$")


class IntakeMutation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_revision: int = Field(ge=0, strict=True)
    mutation_id: UUID


class IntakeAnswer(IntakeMutation):
    question_id: str = Field(min_length=1, max_length=40)
    state: Literal["answered", "unknown", "declined"]
    value: Any = None
    wording: str = Field(default="", max_length=1000)
    locale: Literal["en-US", "es-MX"]
    input_mode: Literal["form", "typed", "voice"] = "form"


class SuggestionOrigin(BaseModel):
    """The patient accepted, unchanged, text quoted from her own message."""

    model_config = ConfigDict(extra="forbid")
    kind: Literal["suggestion"]


class RecordOrigin(BaseModel):
    """The patient tapped medicines from her active list; the server rebuilds the value."""

    model_config = ConfigDict(extra="forbid")
    kind: Literal["record"]
    medication_ids: list[UUID] = Field(default_factory=list, max_length=8)
    addition: str = Field(default="", max_length=1000)

    @field_validator("medication_ids")
    @classmethod
    def unique_ids(cls, value: list[UUID]) -> list[UUID]:
        if len(set(value)) != len(value):
            raise ValueError("Medication ids must be unique")
        return value


class IntakeBatchItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question_id: str = Field(min_length=1, max_length=40)
    state: Literal["answered", "unknown", "declined"]
    value: Any = None
    wording: str = Field(default="", max_length=1000)
    input_mode: Literal["form", "voice"] = "form"
    origin: SuggestionOrigin | RecordOrigin | None = Field(default=None, discriminator="kind")


class IntakeAnswerBatch(IntakeMutation):
    locale: Literal["en-US", "es-MX"]
    items: list[IntakeBatchItem] = Field(min_length=1, max_length=12)

    @field_validator("items")
    @classmethod
    def unique_questions(cls, value: list[IntakeBatchItem]) -> list[IntakeBatchItem]:
        if len({item.question_id for item in value}) != len(value):
            raise ValueError("Each question may appear once")
        return value


class IntakeReply(IntakeMutation):
    question_id: str = Field(min_length=1, max_length=40)
    text: str = Field(min_length=1, max_length=1000)
    locale: Literal["en-US", "es-MX"]
    input_mode: Literal["typed", "voice"] = "typed"


class IntakePreview(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_revision: int = Field(ge=0, strict=True)


class IntakeConfirm(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_revision: int = Field(ge=0, strict=True)
    preview_hash: str = Field(pattern=r"^[a-f0-9]{64}$")
    confirmation_id: UUID
    consent: Literal[True]

    @field_validator("consent", mode="before")
    @classmethod
    def explicit_consent(cls, value: Any) -> bool:
        if value is not True:
            raise ValueError("Explicit consent required")
        return True
