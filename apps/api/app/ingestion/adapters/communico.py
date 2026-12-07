import asyncio
import base64
import json
from datetime import datetime, time, timedelta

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
from app.models import ATLANTA, EventContent

CALENDARS = {
    "dekalb": "https://events.dekalblibrary.org",
    "gwinnettpl": "https://gwinnettpl.libnet.info",
}
_FEED_LIMIT = 500


def _feed_params(location_id: str) -> dict[str, str]:
    filters = {
        "feedType": "ical",
        "filters": {
            "location": [location_id],
            "ages": ["all"],
            "types": ["all"],
            "tags": [],
            "term": "",
            "days": 1,
        },
    }
    return {"data": base64.b64encode(json.dumps(filters, separators=(",", ":")).encode()).decode()}


def _parse_event(event: Event, base: str) -> ParsedEvent:
    uid = calendar_text(event, "UID")
    starts = calendar_date(event, "DTSTART")
    ends = calendar_date(event, "DTEND")
    if starts is None:
        raise ValueError("Missing DTSTART")
    if (
        isinstance(starts, datetime)
        and isinstance(ends, datetime)
        and starts.astimezone(ATLANTA).time() == time.min
        and ends.astimezone(ATLANTA).time() == time(23, 59)
    ):
        starts = starts.astimezone(ATLANTA).date()
        ends = ends.astimezone(ATLANTA).date() + timedelta(days=1)
    modified = calendar_date(event, "LAST-MODIFIED")
    venue = calendar_text(event, "LOCATION").strip(" -")
    status = calendar_text(event, "STATUS").upper()
    all_day = not isinstance(starts, datetime)
    content = EventContent(
        title=calendar_text(event, "SUMMARY"),
        description=calendar_text(event, "DESCRIPTION"),
        starts_at=starts if isinstance(starts, datetime) else None,
        ends_at=ends if isinstance(ends, datetime) else None,
        all_day=all_day,
        start_date=starts if all_day else None,
        end_date=(ends or starts + timedelta(days=1)) if all_day else None,
        venue=venue or None,
        location_kind=location_kind(venue),
        tags=calendar_categories(event),
        source_url=HttpUrl(f"{base}/event/{uid}"),
        status="cancelled" if status == "CANCELLED" else "scheduled",
    )
    return ParsedEvent(uid, content, modified if isinstance(modified, datetime) else None)


async def collect(
    client: httpx.AsyncClient,
    *,
    window_start: datetime,
    window_end: datetime,
    library: str,
) -> SourceCollection:
    base = CALENDARS[library]
    data = await fetch_bytes(client, f"https://api.communico.co/v1/{library}/locations")
    branches = {str(location["id"]): str(location["name"]) for location in json.loads(data)}
    result = SourceCollection()
    for location_id, name in {"all": "All locations", **branches}.items():
        await asyncio.sleep(1)
        with result.issue_if_fails(name):
            data = await fetch_bytes(client, f"{base}/feeds", params=_feed_params(location_id))
            components = [
                part
                for part in calendar_events(data)
                if str(part.get("UID", "")) or str(part.get("SUMMARY", ""))
            ]
            parsed = parse_calendar_events(components, lambda event: _parse_event(event, base))
            result.records_seen += parsed.records_seen
            result.issues.extend(issue for issue in parsed.issues if issue not in result.issues)
            if location_id != "all" and parsed.records_seen >= _FEED_LIMIT:
                message = "Reached the 500-event export cap; coverage may be partial"
                result.issues.append(ParseIssue(name, message))
            result.events.extend(parsed.events)
    return result
