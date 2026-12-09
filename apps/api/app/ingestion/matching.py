import re
import unicodedata
from collections import defaultdict
from dataclasses import dataclass
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from uuid import UUID

from app.ingestion.records import ParsedEvent
from app.models import EventContent


@dataclass(frozen=True)
class Observation:
    source: str
    priority: int
    event: ParsedEvent

    @property
    def key(self) -> tuple[str, str]:
        return self.source, self.event.external_id


def _label(value: str) -> str:
    return " ".join(re.findall(r"\w+", unicodedata.normalize("NFKC", value).casefold()))


def _url(value: str) -> str:
    parts = urlsplit(value)
    query = sorted(
        (key, value)
        for key, value in parse_qsl(parts.query, keep_blank_values=True)
        if not key.casefold().startswith("utm_") and key.casefold() not in {"fbclid", "gclid"}
    )
    return urlunsplit(
        ("https", parts.netloc.casefold(), parts.path.rstrip("/"), urlencode(query), "")
    )


def _when(content: EventContent) -> str:
    if content.all_day:
        return f"{content.timezone}:{content.start_date}"
    return str(content.starts_at) if content.starts_at else ""


def _keys(item: Observation) -> set[tuple[str, ...]]:
    content = item.event.content
    when = _when(content)
    if not when:
        return set()
    title = _label(content.title)
    keys: set[tuple[str, ...]] = set()
    if not item.event.source_url_is_collection:
        url = _url(str(content.source_url))
        keys.update({("source-url", url, when), ("registration", url, title, when)})
    if content.registration_url is not None:
        keys.add(("registration", _url(str(content.registration_url)), title, when))
    if content.venue and content.location_kind == "in_person":
        keys.add(("source-title-venue", item.source, title, when, _label(content.venue)))
        venue = _label(content.venue.split(",", 1)[0])
        if len(venue.split()) >= 3:
            keys.add(("title-venue", title, when, venue))
    return keys


def group_events(
    observations: list[Observation], stored: dict[tuple[str, str], tuple[UUID, str]]
) -> list[list[Observation]]:
    parents = list(range(len(observations)))

    def root(index: int) -> int:
        while parents[index] != index:
            parents[index] = parents[parents[index]]
            index = parents[index]
        return index

    seen: dict[tuple[str, ...], int] = {}
    for index, item in enumerate(observations):
        found = stored.get(item.key)
        for key in _keys(item) | ({("stored-event", str(found[0]))} if found else set()):
            if key in seen:
                parents[root(index)] = root(seen[key])
            seen[key] = index
    groups: dict[int, list[Observation]] = defaultdict(list)
    for index, item in enumerate(observations):
        groups[root(index)].append(item)
    return [
        sorted(group, key=lambda item: (item.priority, item.source, item.event.external_id))
        for group in groups.values()
    ]
