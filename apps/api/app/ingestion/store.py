from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from psycopg import AsyncConnection

from app.ingestion.records import ParsedEvent
from app.models import SourceInput

Listing = tuple[UUID, ParsedEvent, tuple[UUID, str] | None]


class EventStore:
    def __init__(self, connection: AsyncConnection[dict[str, Any]]) -> None:
        self._connection = connection

    async def upsert_source(self, source: SourceInput) -> UUID:
        cursor = await self._connection.execute(
            """
            INSERT INTO eventscout.sources (slug, publisher, url) VALUES (%s, %s, %s)
            ON CONFLICT (slug) DO UPDATE SET
                publisher = EXCLUDED.publisher, url = EXCLUDED.url, updated_at = clock_timestamp()
            RETURNING id
            """,
            (source.slug, source.publisher, source.url),
        )
        row = await cursor.fetchone()
        assert row is not None
        return UUID(str(row["id"]))

    async def upsert_group(self, listings: list[Listing], observed_at: datetime) -> None:
        content = listings[0][1].content
        content_hash = content.content_hash()
        stored = list(dict.fromkeys(found for _, _, found in listings if found))
        event_id = stored[0][0] if stored else uuid4()
        urls = content.model_dump(mode="json", include={"source_url", "registration_url"})
        values = content.model_dump() | urls | {"id": event_id, "content_hash": content_hash}
        async with self._connection.transaction():
            if not stored:
                await self._connection.execute(
                    """
                    INSERT INTO eventscout.event_occurrences (
                        id, title, description, starts_at, ends_at, all_day, start_date, end_date,
                        timezone, venue, location_kind, region, price_status, price_details,
                        audience, tags, source_url, registration_url, status, content_hash
                    ) VALUES (
                        %(id)s, %(title)s, %(description)s, %(starts_at)s, %(ends_at)s,
                        %(all_day)s, %(start_date)s, %(end_date)s, %(timezone)s, %(venue)s,
                        %(location_kind)s, %(region)s, %(price_status)s, %(price_details)s,
                        %(audience)s, %(tags)s, %(source_url)s, %(registration_url)s, %(status)s,
                        %(content_hash)s
                    )
                    """,
                    values,
                )
            elif stored[0][1] != content_hash:
                await self._connection.execute(
                    """
                    UPDATE eventscout.event_occurrences SET (
                        title, description, starts_at, ends_at, all_day, start_date, end_date,
                        timezone, venue, location_kind, region, price_status, price_details,
                        audience, tags, source_url, registration_url, status, content_hash
                    ) = (
                        %(title)s, %(description)s, %(starts_at)s, %(ends_at)s, %(all_day)s,
                        %(start_date)s, %(end_date)s, %(timezone)s, %(venue)s, %(location_kind)s,
                        %(region)s, %(price_status)s, %(price_details)s, %(audience)s, %(tags)s,
                        %(source_url)s, %(registration_url)s, %(status)s, %(content_hash)s
                    )
                    WHERE id = %(id)s
                    """,
                    values,
                )
            if merged := [other for other, _ in stored[1:]]:
                await self._connection.execute(
                    "UPDATE eventscout.source_records SET event_id = %s WHERE event_id = ANY(%s)",
                    (event_id, merged),
                )
                await self._connection.execute(
                    """
                    UPDATE eventscout.event_occurrences SET merged_into = %s
                    WHERE id = ANY(%s) OR merged_into = ANY(%s)
                    """,
                    (event_id, merged, merged),
                )
            async with self._connection.cursor() as records:
                await records.executemany(
                    """
                    INSERT INTO eventscout.source_records
                        (event_id, source_id, external_id, observed_at, raw_payload)
                    VALUES (%s, %s, %s, %s, jsonb_build_object('image_url', %s::text))
                    ON CONFLICT (source_id, external_id) DO UPDATE SET
                        event_id = EXCLUDED.event_id, observed_at = EXCLUDED.observed_at,
                        raw_payload = EXCLUDED.raw_payload, updated_at = clock_timestamp()
                    """,
                    [
                        (event_id, source_id, item.external_id, observed_at, item.image_url)
                        for source_id, item, _ in listings
                    ],
                )
