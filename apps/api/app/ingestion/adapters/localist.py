import re
from datetime import datetime, timedelta

import httpx
from icalendar import Event
from pydantic import HttpUrl

from app.ingestion.adapters.http import fetch_bytes
from app.ingestion.adapters.icalendar_feed import (
    calendar_categories,
    calendar_date,
    calendar_events,
    calendar_text,
    parse_calendar_events,
)
from app.ingestion.adapters.parsing import location_kind
from app.ingestion.records import ParsedEvent, ParseIssue, SourceCollection
from app.models import EventContent

FEED_URL = "https://calendar.gsu.edu/calendar/1.ics"
_PARENT_EXPORT_LIMIT = 1000
_TEAM = re.compile(
    r"(?:Georgia State University|Kennesaw State University|Agnes Scott College) "
    r"(?:Men['’]s|Women['’]s|Football|Volleyball|Baseball|Softball|Beach Volleyball)\b",
    re.I,
)
_LOCAL_VENUE = re.compile(
    r"(?:Atlanta|Kennesaw|Decatur|Marietta|Smyrna|Roswell|Alpharetta|Dunwoody|Clarkston|"
    r"College Park|East Point|Fairburn|Fairbuurn|Carrollton|Johns Creek)\b",
    re.I,
)


def _parse_event(event: Event) -> ParsedEvent:
    starts = calendar_date(event, "DTSTART")
    ends = calendar_date(event, "DTEND")
    if starts is None:
        raise ValueError("Missing DTSTART")
    all_day = not isinstance(starts, datetime)
    venue = calendar_text(event, "LOCATION")
    status = calendar_text(event, "STATUS").upper()
    content = EventContent(
        title=calendar_text(event, "SUMMARY"),
        description=calendar_text(event, "DESCRIPTION"),
        starts_at=starts if isinstance(starts, datetime) else None,
        ends_at=ends if isinstance(ends, datetime) else None,
        all_day=all_day,
        start_date=starts if not isinstance(starts, datetime) else None,
        end_date=(ends or starts + timedelta(days=1))
        if all_day and not isinstance(ends, datetime)
        else None,
        venue=venue or None,
        location_kind=location_kind(venue),
        tags=calendar_categories(event),
        source_url=HttpUrl(calendar_text(event, "URL")),
        status="cancelled" if status == "CANCELLED" else "scheduled",
    )
    updated = calendar_date(event, "LAST-MODIFIED")
    revision = updated if isinstance(updated, datetime) else None
    return ParsedEvent(calendar_text(event, "UID"), content, revision)


def parse_feed(data: bytes) -> tuple[SourceCollection, int]:
    components = calendar_events(data)
    parent_urls = {str(component.get("URL", "")) for component in components} - {""}
    return parse_calendar_events(components, _parse_event), len(parent_urls)


def _discovery_event(event: ParsedEvent) -> bool:
    content = event.content
    title = content.title.casefold()
    if {tag.casefold() for tag in content.tags} & {"academic calendar", "academic dates"}:
        return False
    if content.all_day and not content.venue:
        return False
    if title.endswith(("rehearsal", "practice")):
        return "open to the public" in content.description.casefold()
    return not (_TEAM.match(title) and not _LOCAL_VENUE.match(content.venue or ""))


async def collect(
    client: httpx.AsyncClient,
    *,
    window_start: datetime,
    window_end: datetime,
    url: str = FEED_URL,
) -> SourceCollection:
    parsed, parent_count = parse_feed(await fetch_bytes(client, url))
    parsed.events = [event for event in parsed.events if _discovery_event(event)]
    if parent_count >= _PARENT_EXPORT_LIMIT:
        message = f"Reached the {_PARENT_EXPORT_LIMIT:,}-parent-event cap; coverage is partial"
        parsed.issues.append(ParseIssue(None, message))
    return parsed
