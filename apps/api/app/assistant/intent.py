import json
from dataclasses import dataclass
from datetime import date, timedelta
from enum import StrEnum
from typing import Any, Literal, Self

from openai import AsyncOpenAI
from pydantic import BaseModel, Field, model_validator

from app.catalog import MAX_QUERY_LENGTH, MAX_SEARCH_DAYS, EventFilters
from app.models import Region

INSTRUCTIONS = """\
You turn messages about finding events around Georgia Tech and Atlanta into a search.
Today is {today} in America/New_York.

A developer message gives, as data, the current search from earlier turns, or null for the first
message. Return the complete search after this message: copy everything the message does not
change, so earlier constraints carry over. Never add a constraint the person did not state.

- query: a short standalone description of what to look for, written for semantic search, such
  as "live jazz performances". Mention who it is for, or a venue they name, when they say so,
  but leave out dates, price and format, which have their own fields. Empty when they want any
  event.
- keywords: 1-4 distinctive words or short phrases likely to appear in matching listings,
  including any venue they name. Empty when the query is empty.
- date_from, date_to: the first and last day to search (inclusive), worked out from today;
  "this weekend" is the coming Saturday and Sunday. Without any date so far, or when they drop
  the date limit, use today through 30 days from today.
- region: "gt" only for Georgia Tech or on campus; "atlanta" only when they exclude campus;
  otherwise null. Every event is in the Atlanta area, so "in Atlanta" alone changes nothing.
- price_status: "free" only when they ask for free events; otherwise null.
- location_kind: "online" or "in_person" only when they say so; otherwise null.
- clarification: a short question only when the message cannot become a search, such as a
  greeting. Otherwise null.
"""


class Price(StrEnum):
    FREE = "free"


class SearchState(BaseModel):
    query: str = Field(description="Standalone description to search by meaning")
    keywords: list[str] = Field(description="Distinctive words likely in listings")
    date_from: date = Field(description="First day to search")
    date_to: date = Field(description="Last day to search, inclusive")
    region: Region | None
    price_status: Price | None
    location_kind: Literal["in_person", "online"] | None

    @model_validator(mode="after")
    def cap_window(self) -> Self:
        last_allowed = self.date_from + timedelta(days=MAX_SEARCH_DAYS - 1)

        if self.date_to < self.date_from:
            self.date_to = self.date_from
        elif self.date_to > last_allowed:
            self.date_to = last_allowed

        return self

    def filters(self) -> EventFilters:
        fields = self.model_dump(exclude={"query", "keywords"})
        fields["date_to"] = self.date_to + timedelta(days=1)
        return EventFilters(**fields)

    def keyword_query(self) -> str:
        terms = []

        for keyword in self.keywords:
            term = " ".join(keyword.replace('"', " ").split())
            if term:
                terms.append(f'"{term}"' if " " in term else term)

        return " or ".join(terms)[:MAX_QUERY_LENGTH]


class SearchIntent(SearchState):
    clarification: str | None = Field(description="Question to ask when no search is possible")


@dataclass(frozen=True)
class ChatContext:
    openai: AsyncOpenAI
    model: str
    message: str
    today: date

    async def parse_intent(self, previous: SearchState | None) -> SearchIntent:
        context = {"current_search": previous.model_dump(mode="json") if previous else None}
        return await self.structured(INSTRUCTIONS, context, SearchIntent, 20)

    async def structured[T: BaseModel](
        self,
        instructions: str,
        context: dict[str, Any],
        schema: type[T],
        timeout: float,
    ) -> T:
        today = self.today
        response = await self.openai.responses.parse(
            model=self.model,
            instructions=instructions.format(today=f"{today:%A, %B} {today.day}, {today.year}"),
            input=[
                {"role": "developer", "content": json.dumps(context, ensure_ascii=False)},
                {"role": "user", "content": self.message},
            ],
            text_format=schema,
            reasoning={"effort": "low"},
            store=False,
            timeout=timeout,
        )

        if response.output_parsed is None:
            raise ValueError("The model returned no answer")

        return response.output_parsed
