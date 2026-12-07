from datetime import datetime
from typing import Any
from uuid import UUID

from psycopg import AsyncConnection, sql

from app.ingestion.records import ParsedEvent
from app.models import EventContent, SourceInput

_CONTENT_COLUMNS = tuple(EventContent.model_fields)
_COLUMN_NAMES = sql.SQL(", ").join(sql.Identifier(name) for name in _CONTENT_COLUMNS)
_CONTENT_PLACEHOLDERS = sql.SQL(", ").join(sql.Placeholder() for _ in _CONTENT_COLUMNS)
_CONTENT_ASSIGNMENTS = sql.SQL(", ").join(
    sql.SQL("{} = %s").format(sql.Identifier(name)) for name in _CONTENT_COLUMNS
)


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

    async def upsert_group(
        self, members: list[tuple[UUID, ParsedEvent]], observed_at: datetime
    ) -> None:
        content_hash = members[0][1].content.content_hash()
        values = _content_values(members[0][1].content)
        async with self._connection.transaction():
            cursor = await self._connection.execute(
                """
                SELECT r.event_id, e.content_hash
                FROM unnest(%s::uuid[], %s::text[])
                    WITH ORDINALITY AS m(source_id, external_id, ordinal)
                JOIN eventscout.source_records r USING (source_id, external_id)
                JOIN eventscout.event_occurrences e ON e.id = r.event_id
                ORDER BY m.ordinal
                """,
                (
                    [source_id for source_id, _ in members],
                    [item.external_id for _, item in members],
                ),
            )
            stored = await cursor.fetchall()
            if stored:
                event_id = stored[0]["event_id"]
                if stored[0]["content_hash"] != content_hash:
                    await self._connection.execute(
                        sql.SQL(
                            "UPDATE eventscout.event_occurrences SET {}, content_hash = %s "
                            "WHERE id = %s"
                        ).format(_CONTENT_ASSIGNMENTS),
                        (*values, content_hash, event_id),
                    )
            else:
                cursor = await self._connection.execute(
                    sql.SQL(
                        "INSERT INTO eventscout.event_occurrences ({}, content_hash) "
                        "VALUES ({}, %s) RETURNING id"
                    ).format(_COLUMN_NAMES, _CONTENT_PLACEHOLDERS),
                    (*values, content_hash),
                )
                event = await cursor.fetchone()
                assert event is not None
                event_id = event["id"]
            if merge_ids := sorted({row["event_id"] for row in stored} - {event_id}, key=str):
                await self._connection.execute(
                    "UPDATE eventscout.source_records SET event_id = %s WHERE event_id = ANY(%s)",
                    (event_id, merge_ids),
                )
                await self._connection.execute(
                    """
                    UPDATE eventscout.event_occurrences SET merged_into = %s
                    WHERE id = ANY(%s) OR merged_into = ANY(%s)
                    """,
                    (event_id, merge_ids, merge_ids),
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
                        for source_id, item in members
                    ],
                )


def _content_values(content: EventContent) -> tuple[Any, ...]:
    fields = content.model_dump(mode="python")
    fields["source_url"] = str(content.source_url)
    fields["registration_url"] = (
        str(content.registration_url) if content.registration_url is not None else None
    )
    return tuple(fields[name] for name in _CONTENT_COLUMNS)
