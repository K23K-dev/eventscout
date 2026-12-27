from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Any, Literal
from uuid import UUID, uuid4

from psycopg import AsyncConnection, sql

from app.ingestion.matching import Observation, StoredEvent, StoredEvents
from app.models import EventContent, SourceInput
from app.settings import Settings

_FIELDS = (*EventContent.model_fields, "content_hash")
_COLUMNS = sql.SQL(", ").join(map(sql.Identifier, _FIELDS))
_VALUES = sql.SQL(", ").join(map(sql.Placeholder, _FIELDS))
_INSERT = sql.SQL("INSERT INTO eventscout.event_occurrences (id, {}) VALUES (%(id)s, {})").format(
    _COLUMNS, _VALUES
)
_UPDATE = sql.SQL("UPDATE eventscout.event_occurrences SET ({}) = ({}) WHERE id = %(id)s").format(
    _COLUMNS, _VALUES
)


@asynccontextmanager
async def stage_connection(
    settings: Settings, stage: Literal["catalog-import", "search-index"]
) -> AsyncIterator[AsyncConnection[dict[str, Any]]]:
    async with settings.connect() as connection:
        cursor = await connection.execute(
            "SELECT pg_try_advisory_lock(hashtextextended(%s, 0)) AS acquired",
            (f"eventscout:{stage}",),
        )
        lock = await cursor.fetchone()
        if not lock or not lock["acquired"]:
            raise RuntimeError(f"Another {stage} run is active")
        yield connection


class EventStore:
    def __init__(self, connection: AsyncConnection[dict[str, Any]]) -> None:
        self._connection = connection

    async def stored(self, observations: list[Observation]) -> StoredEvents:
        if not observations:
            return {}
        cursor = await self._connection.execute(
            """SELECT r.source_id, r.external_id, r.event_id, e.content_hash
               FROM unnest(%s::uuid[], %s::text[]) AS batch(source_id, external_id)
               JOIN eventscout.source_records r USING (source_id, external_id)
               JOIN eventscout.event_occurrences e ON e.id = r.event_id""",
            (
                [item.source_id for item in observations],
                [item.event.external_id for item in observations],
            ),
        )
        return {
            (row["source_id"], row["external_id"]): StoredEvent(
                row["event_id"], row["content_hash"]
            )
            for row in await cursor.fetchall()
        }

    async def upsert_sources(self, sources: list[SourceInput]) -> dict[str, UUID]:
        cursor = await self._connection.execute(
            """INSERT INTO eventscout.sources (slug, publisher, url)
               SELECT * FROM unnest(%s::text[], %s::text[], %s::text[])
               ON CONFLICT (slug) DO UPDATE SET
                   publisher = EXCLUDED.publisher, url = EXCLUDED.url,
                   updated_at = clock_timestamp()
               RETURNING slug, id""",
            (
                [source.slug for source in sources],
                [source.publisher for source in sources],
                [source.url for source in sources],
            ),
        )
        return {row["slug"]: row["id"] for row in await cursor.fetchall()}

    async def upsert_group(
        self, group: list[Observation], stored: StoredEvents, observed_at: datetime
    ) -> None:
        content = group[0].event.content
        matches = list(dict.fromkeys(stored[item.key] for item in group if item.key in stored))
        primary = matches[0] if matches else None
        merged = [match.event_id for match in matches[1:]]

        async with self._connection.transaction():
            event_id = await self._save_event(content, primary)
            if merged:
                await self._merge_events(event_id, merged)
            await self._save_listings(event_id, group, observed_at)

    async def _save_event(self, content: EventContent, primary: StoredEvent | None) -> UUID:
        content_hash = content.content_hash()
        if primary and primary.content_hash == content_hash:
            return primary.event_id

        event_id = primary.event_id if primary else uuid4()
        values = content.model_dump()
        values.update(content.model_dump(mode="json", include={"source_url", "registration_url"}))
        values.update(id=event_id, content_hash=content_hash)
        await self._connection.execute(_UPDATE if primary else _INSERT, values)
        return event_id

    async def _merge_events(self, event_id: UUID, merged: list[UUID]) -> None:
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

    async def _save_listings(
        self, event_id: UUID, group: list[Observation], observed_at: datetime
    ) -> None:
        rows = [
            (event_id, item.source_id, item.event.external_id, observed_at, item.event.image_url)
            for item in group
        ]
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
                rows,
            )
