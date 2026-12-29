import re
import unicodedata
from collections import defaultdict
from collections.abc import Iterator
from typing import NamedTuple
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from uuid import UUID

from app.calendars.records import ParsedEvent


class StoredEvent(NamedTuple):
    event_id: UUID
    content_hash: str


type StoredEvents = dict[tuple[UUID, str], StoredEvent]


class Observation(NamedTuple):
    source_id: UUID
    priority: int
    event: ParsedEvent

    @property
    def key(self) -> tuple[UUID, str]:
        return self.source_id, self.event.external_id


def group_events(observations: list[Observation], stored: StoredEvents) -> list[list[Observation]]:
    parents = list(range(len(observations)))

    def root(index: int) -> int:
        while parents[index] != index:
            parents[index] = parents[parents[index]]
            index = parents[index]
        return index

    seen: dict[tuple[str, ...], int] = {}
    for index, item in enumerate(observations):
        for key in match_keys(item, stored):
            prior = seen.setdefault(key, index)
            if prior != index:
                parents[root(index)] = root(prior)

    groups: dict[int, list[Observation]] = defaultdict(list)
    for index, item in enumerate(observations):
        groups[root(index)].append(item)

    return [sorted(group, key=lambda item: (item.priority, item.key)) for group in groups.values()]


def match_keys(item: Observation, stored: StoredEvents) -> Iterator[tuple[str, ...]]:
    if found := stored.get(item.key):
        yield "stored-event", str(found.event_id)

    content = item.event.content
    if content.all_day:
        when = f"{content.timezone}:{content.start_date}"
    elif content.starts_at is not None:
        when = str(content.starts_at)
    else:
        return

    title = normalize_label(content.title)
    if not item.event.source_url_is_collection:
        url = normalize_url(str(content.source_url))
        yield "source-url", url, when
        yield "registration", url, title, when

    if content.registration_url is not None:
        yield "registration", normalize_url(str(content.registration_url)), title, when

    if content.venue and content.location_kind == "in_person":
        full_venue = normalize_label(content.venue)
        yield "source-title-venue", str(item.source_id), title, when, full_venue

        building = normalize_label(content.venue.split(",", 1)[0])
        if len(building.split()) >= 3:
            venue = full_venue if content.has_room else building
            yield "title-venue", title, when, venue


def normalize_label(value: str) -> str:
    return " ".join(re.findall(r"\w+", unicodedata.normalize("NFKC", value).casefold()))


def normalize_url(value: str) -> str:
    parts = urlsplit(value)
    params = []

    for name, param in parse_qsl(parts.query, keep_blank_values=True):
        key = name.casefold()
        if key.startswith("utm_") or key in {"fbclid", "gclid"}:
            continue
        params.append((name, param))

    query = urlencode(sorted(params))
    return urlunsplit(("https", parts.netloc.casefold(), parts.path.rstrip("/"), query, ""))
