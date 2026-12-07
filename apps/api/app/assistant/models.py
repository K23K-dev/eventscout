from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.assistant.intent import SearchState
from app.events.models import EventResponse


class TurnRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    message: str = Field(min_length=1, max_length=500)
    search: SearchState | None = Field(
        default=None, description="The search the last answer returned, to follow up on it."
    )

    @field_validator("search")
    @classmethod
    def small_search(cls, value: SearchState | None) -> SearchState | None:
        if value is not None and len(value.model_dump_json()) > 2000:
            raise ValueError("The search is too large")
        return value


class TurnAnswer(BaseModel):
    reply: str | None = Field(default=None, description="Cites cards inline as [n].")
    cards: list[EventResponse] = Field(default_factory=list)
    clarification: str | None = Field(default=None, description="A question instead of results.")
    note: str | None = Field(default=None, description="Why a written reply is missing.")
    search: SearchState | None = Field(default=None, description="Send back to follow up.")
