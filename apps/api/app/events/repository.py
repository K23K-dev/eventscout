from datetime import datetime, time
from typing import Any, LiteralString
from uuid import UUID

from psycopg import AsyncConnection

from app.events.schemas import EventFilters, EventPage, EventResponse
from app.models import ATLANTA


class EventRepository:
    def __init__(self, connection: AsyncConnection[dict[str, Any]]) -> None:
        self._connection = connection

    async def search(self, filters: EventFilters) -> EventPage:
        where, values = _where(filters)
        cursor = await self._connection.execute(
            f"SELECT count(*) AS total FROM eventscout.event_cards WHERE {where}", values
        )
        total = (await cursor.fetchone() or {"total": 0})["total"]
        rank = (
            "ts_rank_cd(search_document, websearch_to_tsquery('english', %(q)s), 32) DESC,"
            if filters.q
            else ""
        )
        offset = (filters.page - 1) * filters.page_size
        items = await self._cards(
            f"{where} ORDER BY {rank} starts < %(window_start)s, starts, id "
            "LIMIT %(limit)s OFFSET %(offset)s",
            values | {"limit": filters.page_size, "offset": offset},
        )
        return EventPage(
            items=items,
            total=total,
            page=filters.page,
            page_size=filters.page_size,
            has_more=offset + len(items) < total,
        )

    async def get(self, event_id: UUID) -> EventResponse | None:
        events = await self._cards(
            "id = (SELECT COALESCE(merged_into, id) FROM eventscout.event_occurrences "
            "WHERE id = %(id)s)",
            {"id": event_id},
        )
        return events[0] if events else None

    async def get_many(self, event_ids: list[UUID], filters: EventFilters) -> list[EventResponse]:
        where, values = _where(filters.model_copy(update={"q": None}))
        return await self._cards(f"id = ANY(%(ids)s) AND {where}", values | {"ids": event_ids})

    async def _cards(self, where: LiteralString, values: dict[str, Any]) -> list[EventResponse]:
        cursor = await self._connection.execute(
            f"""SELECT id, title, description, starts_at, ends_at, all_day, start_date, end_date,
                timezone, venue, location_kind, region, price_status, price_details, audience,
                tags, source_url, registration_url, status, sources, summary, topics, image_url
            FROM eventscout.event_cards WHERE {where}""",
            values,
        )
        return [EventResponse.model_validate(row) for row in await cursor.fetchall()]


def _where(filters: EventFilters) -> tuple[LiteralString, dict[str, Any]]:
    conditions: list[LiteralString] = [
        "status = 'scheduled'",
        "starts < %(window_end)s",
        "(ends > %(window_start)s OR starts >= %(window_start)s)",
    ]
    if filters.q:
        conditions.append("search_document @@ websearch_to_tsquery('english', %(q)s)")
    if filters.region:
        conditions.append("region = %(region)s")
    if filters.location_kind:
        conditions.append("location_kind = %(location_kind)s")
    if filters.price_status:
        conditions.append("price_status = %(price_status)s")
    if filters.topic:
        conditions.append("%(topic)s = ANY(topics)")
    values = filters.model_dump() | {
        "window_start": datetime.combine(filters.date_from, time.min, ATLANTA),
        "window_end": datetime.combine(filters.end_date, time.min, ATLANTA),
    }
    return " AND ".join(conditions), values
