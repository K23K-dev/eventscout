import asyncio
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID

import httpx

from app.calendars.records import SourceCollection, in_window
from app.calendars.sources import SOURCES
from app.ingestion.matching import Observation, StoredEvents, group_events
from app.ingestion.store import EventStore, stage_connection
from app.settings import Settings

MAX_WRITERS = 4


@dataclass(frozen=True)
class SourceReport:
    source: str
    records_seen: int
    records_accepted: int
    issues: list[str]

    @property
    def failed(self) -> bool:
        return self.records_accepted == 0 and bool(self.issues)


@dataclass(frozen=True)
class ImportReport:
    sources: list[SourceReport]
    unique_events: int

    @property
    def failed(self) -> bool:
        return bool(self.sources) and all(source.failed for source in self.sources)


async def collect(
    start: datetime,
    end: datetime,
    source_ids: dict[str, UUID],
) -> tuple[list[Observation], list[SourceReport]]:
    async with httpx.AsyncClient(
        headers={"User-Agent": "EventScout/0.1 (public calendar event discovery)"},
        timeout=25,
        follow_redirects=True,
        transport=httpx.AsyncHTTPTransport(retries=2, limits=httpx.Limits(max_connections=8)),
    ) as client:
        collections = await asyncio.gather(
            *(source.collect(client, window_start=start, window_end=end) for source in SOURCES),
            return_exceptions=True,
        )

    observations: list[Observation] = []
    reports: list[SourceReport] = []

    for priority, (source, collection) in enumerate(zip(SOURCES, collections, strict=True)):
        slug = source.config.slug
        if isinstance(collection, BaseException):
            message = f"Collection failed ({type(collection).__name__})"
            collection = SourceCollection(issues=[message])

        latest = {event.external_id: event for event in collection.events}
        reports.append(
            SourceReport(
                source=slug,
                records_seen=collection.records_seen,
                records_accepted=len(latest),
                issues=collection.issues,
            )
        )

        source_id = source_ids[slug]
        observations.extend(Observation(source_id, priority, event) for event in latest.values())

    return observations, reports


def prepare_groups(
    observations: list[Observation],
    stored: StoredEvents,
    start: datetime,
    end: datetime,
) -> tuple[list[list[Observation]], int]:
    def overlaps(item: Observation) -> bool:
        return in_window(item.event.content, start, end)

    eligible = [item for item in observations if item.key in stored or overlaps(item)]
    groups = group_events(eligible, stored)

    unique_events = 0
    for group in groups:
        primary = group[0]
        if primary.event.content.status != "scheduled":
            continue
        if primary.key in stored and not overlaps(primary):
            continue
        unique_events += 1

    return groups, unique_events


async def run_import(settings: Settings) -> ImportReport:
    start = datetime.now(UTC)
    end = start + timedelta(days=90)
    async with stage_connection(settings, "catalog-import") as connection:
        store = EventStore(connection)
        source_ids = await store.upsert_sources([source.config for source in SOURCES])
        observations, reports = await collect(start, end, source_ids)
        observed_at = datetime.now(UTC)
        stored = await store.stored(observations)
        groups, unique_events = prepare_groups(observations, stored, start, end)

        async def write_groups(assigned: list[list[Observation]]) -> None:
            async with settings.connect() as writer:
                writer_store = EventStore(writer)
                for group in assigned:
                    await writer_store.upsert_group(group, stored, observed_at)

        async with asyncio.TaskGroup() as tasks:
            for index in range(min(MAX_WRITERS, len(groups))):
                tasks.create_task(write_groups(groups[index::MAX_WRITERS]))
    return ImportReport(sources=reports, unique_events=unique_events)
