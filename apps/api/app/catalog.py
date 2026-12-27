from datetime import date, datetime, time, timedelta
from typing import Any, LiteralString, Self
from uuid import UUID

from psycopg import AsyncConnection, sql
from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.models import ATLANTA, EventContent, LocationKind, PriceStatus, Region, SourceInput, Topic

EXACT_FILTERS: tuple[LiteralString, ...] = ("region", "location_kind", "price_status")


class EventFilters(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    q: str | None = Field(default=None, max_length=200)
    date_from: date = Field(default_factory=lambda: datetime.now(ATLANTA).date())
    date_to: date | None = None
    region: Region | None = None
    location_kind: LocationKind | None = None
    price_status: PriceStatus | None = None
    topic: Topic | None = None
    page: int = Field(default=1, ge=1, le=10_000)
    page_size: int = Field(default=20, ge=1, le=100)

    @property
    def offset(self) -> int:
        return (self.page - 1) * self.page_size

    @property
    def end_date(self) -> date:
        return self.date_to or self.date_from + timedelta(days=30)

    def window(self) -> tuple[datetime, datetime]:
        return (
            datetime.combine(self.date_from, time.min, ATLANTA),
            datetime.combine(self.end_date, time.min, ATLANTA),
        )

    @model_validator(mode="after")
    def validate_window(self) -> Self:
        if not 1 <= (self.end_date - self.date_from).days <= 90:
            raise ValueError("date_to must be after date_from and no more than 90 days later")
        return self


class EventResponse(EventContent):
    id: UUID
    sources: list[SourceInput]
    summary: str | None = Field(default=None, description="One-line summary written by enrichment.")
    topics: list[str] = Field(default_factory=list, description="1-3 enrichment Topic values.")
    image_url: str | None = Field(default=None, description="A picture the calendar published.")


class EventPage(BaseModel):
    items: list[EventResponse]
    total: int
    page: int
    page_size: int
    has_more: bool


_COLUMNS = sql.SQL(", ").join(map(sql.Identifier, EventResponse.model_fields))
_SELECT = sql.SQL("SELECT {} FROM eventscout.event_cards WHERE ").format(_COLUMNS)


class EventRepository:
    def __init__(self, connection: AsyncConnection[dict[str, Any]]) -> None:
        self._connection = connection

    async def search(self, filters: EventFilters) -> EventPage:
        where, values = _where(filters)
        cursor = await self._connection.execute(
            f"SELECT count(*) AS total FROM eventscout.event_cards WHERE {where}", values
        )
        count = await cursor.fetchone()
        total = count["total"] if count else 0
        items = await self.ranked_page(filters)
        return EventPage(
            items=items,
            total=total,
            page=filters.page,
            page_size=filters.page_size,
            has_more=filters.offset + len(items) < total,
        )

    async def ranked_page(self, filters: EventFilters) -> list[EventResponse]:
        where, values = _where(filters)
        values["offset"] = filters.offset
        return await self._cards(f"{where} {_ranking(filters)} OFFSET %(offset)s", values)

    async def ranked_ids(self, filters: EventFilters) -> list[UUID]:
        where, values = _where(filters)
        cursor = await self._connection.execute(
            f"SELECT id FROM eventscout.event_cards WHERE {where} {_ranking(filters)}", values
        )
        return [row["id"] for row in await cursor.fetchall()]

    async def get(self, event_id: UUID) -> EventResponse | None:
        events = await self._cards(
            "id = (SELECT COALESCE(merged_into, id) FROM eventscout.event_occurrences "
            "WHERE id = %(id)s)",
            {"id": event_id},
        )
        return events[0] if events else None

    async def get_many(self, event_ids: list[UUID], filters: EventFilters) -> list[EventResponse]:
        if not event_ids:
            return []
        where, values = _where(filters.model_copy(update={"q": None}))
        return await self._cards(f"id = ANY(%(ids)s) AND {where}", values | {"ids": event_ids})

    async def _cards(self, where: LiteralString, values: dict[str, Any]) -> list[EventResponse]:
        cursor = await self._connection.execute(_SELECT + sql.SQL(where), values)
        return [EventResponse.model_validate(row) for row in await cursor.fetchall()]


def _ranking(filters: EventFilters) -> LiteralString:
    rank = ""
    if filters.q:
        rank = "ts_rank_cd(search_document, websearch_to_tsquery('english', %(q)s), 32) DESC,"
    return f"ORDER BY {rank} starts < %(window_start)s, starts, id LIMIT %(page_size)s"


def _where(filters: EventFilters) -> tuple[LiteralString, dict[str, Any]]:
    conditions: list[LiteralString] = [
        "status = 'scheduled'",
        "starts < %(window_end)s",
        "(ends > %(window_start)s OR starts >= %(window_start)s)",
    ]
    if filters.q:
        conditions.append("search_document @@ websearch_to_tsquery('english', %(q)s)")
    for name in EXACT_FILTERS:
        if getattr(filters, name) is not None:
            conditions.append(f"{name} = %({name})s")
    if filters.topic:
        conditions.append("%(topic)s = ANY(topics)")
    values = filters.model_dump()
    values["window_start"], values["window_end"] = filters.window()
    return " AND ".join(conditions), values
