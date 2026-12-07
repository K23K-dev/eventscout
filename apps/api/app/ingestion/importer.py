import asyncio
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import httpx
from psycopg import AsyncConnection

from app.database import connect_database
from app.ingestion.matching import Observation, group_events
from app.ingestion.records import in_window
from app.ingestion.sources import SOURCES, CalendarSource
from app.ingestion.store import EventStore
from app.settings import Settings

_PRIORITY = {slug: index for index, slug in enumerate(SOURCES)}


@dataclass
class SourceReport:
    source: str
    records_seen: int = 0
    issues: list[str] = field(default_factory=list)


@dataclass
class ImportReport:
    sources: list[SourceReport] = field(default_factory=list)
    unique_events: int = 0

    @property
    def failed(self) -> bool:
        return bool(self.sources) and all(
            source.records_seen == 0 and source.issues for source in self.sources
        )


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(
        headers={"User-Agent": "EventScout/0.1 (public calendar event discovery)"},
        timeout=httpx.Timeout(25),
        follow_redirects=True,
        transport=httpx.AsyncHTTPTransport(retries=2, limits=httpx.Limits(max_connections=8)),
    )


async def _collect(
    sources: list[CalendarSource], start: datetime, end: datetime, report: ImportReport
) -> list[Observation]:
    async with _client() as client:
        collections = await asyncio.gather(
            *(source.collect(client, window_start=start, window_end=end) for source in sources),
            return_exceptions=True,
        )
    observations: list[Observation] = []
    for source, collection, summary in zip(sources, collections, report.sources, strict=True):
        if isinstance(collection, BaseException):
            summary.issues.append(f"Collection failed ({type(collection).__name__})")
            continue
        summary.records_seen = collection.records_seen
        summary.issues.extend(
            f"{issue.external_id or 'feed'}: {issue.message}" for issue in collection.issues
        )
        latest = {event.external_id: event for event in collection.events}
        observations.extend(
            Observation(source.config.slug, _PRIORITY[source.config.slug], event)
            for event in latest.values()
        )
    return observations


async def _stored(connection: AsyncConnection[dict[str, Any]]) -> dict[tuple[str, str], UUID]:
    cursor = await connection.execute(
        """SELECT s.slug, r.external_id, r.event_id FROM eventscout.source_records r
           JOIN eventscout.sources s ON s.id = r.source_id"""
    )
    return {(row["slug"], row["external_id"]): row["event_id"] for row in await cursor.fetchall()}


def _groups(
    observations: list[Observation],
    stored: dict[tuple[str, str], UUID],
    start: datetime,
    end: datetime,
    report: ImportReport,
) -> list[list[Observation]]:
    groups = group_events(
        [
            observation
            for observation in observations
            if (observation.source, observation.event.external_id) in stored
            or in_window(observation.event.content, start, end)
        ],
        stored,
    )
    report.unique_events = sum(
        any(
            member.event.content.status == "scheduled"
            and in_window(member.event.content, start, end)
            for member in group
        )
        for group in groups
    )
    return groups


async def run_import(settings: Settings, *, source_names: list[str] | None = None) -> ImportReport:
    sources = [SOURCES[name] for name in dict.fromkeys(source_names or SOURCES)]
    start = datetime.now(UTC)
    end = start + timedelta(days=90)
    report = ImportReport(sources=[SourceReport(source=source.config.slug) for source in sources])
    async with connect_database(settings) as connection:
        cursor = await connection.execute(
            "SELECT pg_try_advisory_lock("
            "hashtextextended('eventscout:catalog-import', 0)) AS acquired"
        )
        lock = await cursor.fetchone()
        if not lock or not lock["acquired"]:
            raise RuntimeError("Another catalog import is already running")
        store = EventStore(connection)
        source_ids: dict[str, UUID] = {}
        stored = await _stored(connection)
        for source in sources:
            source_ids[source.config.slug] = await store.upsert_source(source.config)
        observations = await _collect(sources, start, end, report)
        observed_at = datetime.now(UTC)
        groups = _groups(observations, stored, start, end, report)

        async def write(part: list[list[Observation]]) -> None:
            async with connect_database(settings) as writer:
                writer_store = EventStore(writer)
                for group in part:
                    members = [(source_ids[member.source], member.event) for member in group]
                    await writer_store.upsert_group(members, observed_at)

        async with asyncio.TaskGroup() as tasks:
            for index in range(min(4, len(groups))):
                tasks.create_task(write(groups[index::4]))
    return report
