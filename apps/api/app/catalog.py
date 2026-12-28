from datetime import date, datetime, time, timedelta
from typing import Any, LiteralString, Self
from uuid import UUID

from psycopg import AsyncConnection, sql
from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.models import ATLANTA, EventContent, LocationKind, PriceStatus, Region, SourceInput, Topic

MAX_QUERY_LENGTH = 200
MAX_SEARCH_DAYS = 90
EXACT_FILTERS: tuple[LiteralString, ...] = ("region", "location_kind", "price_status")


class EventFilters(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    q: str | None = Field(default=None, max_length=MAX_QUERY_LENGTH)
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
        days = (self.end_date - self.date_from).days
        if not 1 <= days <= MAX_SEARCH_DAYS:
            raise ValueError(
                f"date_to must be after date_from and no more than {MAX_SEARCH_DAYS} days later"
            )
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


TEXT_QUERY = "websearch_to_tsquery('english', %(q)s)"
COLUMNS = sql.SQL(", ").join(map(sql.Identifier, EventResponse.model_fields))
SELECT = sql.SQL("SELECT {} FROM eventscout.event_cards WHERE ").format(COLUMNS)


class EventRepository:
    def __init__(self, connection: AsyncConnection[dict[str, Any]]) -> None:
        self.connection = connection

    async def search(self, filters: EventFilters) -> EventPage:
        where, values = build_where(filters)
        cursor = await self.connection.execute(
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
        where, values = build_where(filters)
        values["offset"] = filters.offset
        return await self.cards(f"{where} {ranking(filters)} OFFSET %(offset)s", values)

    async def ranked_ids(self, filters: EventFilters) -> list[UUID]:
        where, values = build_where(filters)
        cursor = await self.connection.execute(
            f"SELECT id FROM eventscout.event_cards WHERE {where} {ranking(filters)}", values
        )
        return [row["id"] for row in await cursor.fetchall()]

    async def get(self, event_id: UUID) -> EventResponse | None:
        events = await self.cards(
            "id = (SELECT COALESCE(merged_into, id) FROM eventscout.event_occurrences "
            "WHERE id = %(id)s)",
            {"id": event_id},
        )
        return events[0] if events else None

    async def get_many(self, event_ids: list[UUID], filters: EventFilters) -> list[EventResponse]:
        if not event_ids:
            return []
        where, values = build_where(filters.model_copy(update={"q": None}))
        return await self.cards(f"id = ANY(%(ids)s) AND {where}", values | {"ids": event_ids})

    async def cards(self, where: LiteralString, values: dict[str, Any]) -> list[EventResponse]:
        cursor = await self.connection.execute(SELECT + sql.SQL(where), values)
        return [EventResponse.model_validate(row) for row in await cursor.fetchall()]


def ranking(filters: EventFilters) -> LiteralString:
    order_by: LiteralString = "starts < %(window_start)s, starts, id"
    if filters.q:
        order_by = f"ts_rank_cd(search_document, {TEXT_QUERY}, 32) DESC, {order_by}"
    return f"ORDER BY {order_by} LIMIT %(page_size)s"


def build_where(filters: EventFilters) -> tuple[LiteralString, dict[str, Any]]:
    values = filters.model_dump(exclude_none=True)
    values["window_start"], values["window_end"] = filters.window()

    conditions: list[LiteralString] = [
        "status = 'scheduled'",
        "starts < %(window_end)s",
        "(ends > %(window_start)s OR starts >= %(window_start)s)",
    ]

    if filters.q:
        conditions.append(f"search_document @@ {TEXT_QUERY}")
    conditions.extend(f"{name} = %({name})s" for name in EXACT_FILTERS if name in values)
    if filters.topic:
        conditions.append("%(topic)s = ANY(topics)")

    return " AND ".join(conditions), values
