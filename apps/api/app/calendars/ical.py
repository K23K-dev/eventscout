import asyncio
import base64
import json
import re
from datetime import date, datetime, time, timedelta

import httpx
from icalendar import Calendar, Event
from pydantic import HttpUrl

from app.calendars.parsing import fetch_bytes, location_kind
from app.calendars.records import ParsedEvent, SourceCollection
from app.models import ATLANTA, EventContent


def calendar_text(event: Event, key: str) -> str:
    value = event.get(key)
    if isinstance(value, list):
        raise ValueError(f"Repeated {key} property")
    return str(value).strip() if value is not None else ""


def _calendar_date(event: Event, key: str) -> date | None:
    value: object = event.decoded(key, None)
    return value if isinstance(value, date) else None


def _calendar_event(event: Event, communico_base: str | None) -> ParsedEvent:
    uid = calendar_text(event, "UID") if communico_base else None
    starts = _calendar_date(event, "DTSTART")
    ends = _calendar_date(event, "DTEND")
    if starts is None:
        raise ValueError("Missing DTSTART")
    venue = calendar_text(event, "LOCATION")
    if communico_base:
        venue = venue.strip(" -")
        if isinstance(starts, datetime) and isinstance(ends, datetime):
            local_start = starts.astimezone(ATLANTA)
            local_end = ends.astimezone(ATLANTA)
            if local_start.time() == time.min and local_end.time() == time(23, 59):
                starts = local_start.date()
                ends = local_end.date() + timedelta(days=1)
    status = calendar_text(event, "STATUS").upper()
    all_day = not isinstance(starts, datetime)
    end_date = None
    if all_day and (communico_base or not isinstance(ends, datetime)):
        end_date = ends or starts + timedelta(days=1)
    content = EventContent(
        title=calendar_text(event, "SUMMARY"),
        description=calendar_text(event, "DESCRIPTION"),
        starts_at=starts if isinstance(starts, datetime) else None,
        ends_at=ends if isinstance(ends, datetime) else None,
        all_day=all_day,
        start_date=starts if all_day else None,
        end_date=end_date,
        venue=venue or None,
        location_kind=location_kind(venue),
        tags=event.categories,
        source_url=HttpUrl(
            f"{communico_base}/event/{uid}" if communico_base else calendar_text(event, "URL")
        ),
        status="cancelled" if status == "CANCELLED" else "scheduled",
    )
    if uid is None:
        uid = calendar_text(event, "UID")
    return ParsedEvent(uid, content)


def parse_calendar_events(data: bytes, *, communico_base: str | None = None) -> SourceCollection:
    try:
        calendar = Calendar.from_ical(data)
    except (ValueError, TypeError) as exc:
        raise ValueError("Publisher returned invalid iCalendar data") from exc
    result = SourceCollection()
    for part in calendar.walk("VEVENT"):
        if not isinstance(part, Event):
            continue
        if communico_base and not (str(part.get("UID", "")) or str(part.get("SUMMARY", ""))):
            continue
        result.records_seen += 1
        with result.issue_if_fails(str(part.get("UID", "")) or None):
            if any(key in part for key in ("RRULE", "RDATE", "EXDATE", "RECURRENCE-ID")):
                raise ValueError("Unexpanded calendar recurrence is unsupported")
            result.events.append(_calendar_event(part, communico_base))
    return result


GSU_FEED_URL = "https://calendar.gsu.edu/calendar/1.ics"
_COLLEGE_TEAM = re.compile(
    r"(?:Georgia State University|Kennesaw State University|Agnes Scott College) "
    r"(?:Men['’]s|Women['’]s|Football|Volleyball|Baseball|Softball|Beach Volleyball)\b",
    re.IGNORECASE,
)
_LOCAL_CITIES = (
    "Alpharetta",
    "Atlanta",
    "Carrollton",
    "Clarkston",
    "College Park",
    "Decatur",
    "Dunwoody",
    "East Point",
    "Fairburn",
    "Fairbuurn",
    "Johns Creek",
    "Kennesaw",
    "Marietta",
    "Roswell",
    "Smyrna",
)
_CITY_NAMES = "|".join(map(re.escape, _LOCAL_CITIES))
_LOCAL_VENUE = re.compile(rf"(?:{_CITY_NAMES})\b", re.IGNORECASE)


def _include_localist_event(event: ParsedEvent) -> bool:
    content = event.content
    title = content.title.casefold()
    tags = {tag.casefold() for tag in content.tags}
    if tags.intersection({"academic calendar", "academic dates"}):
        return False
    if content.all_day and not content.venue:
        return False
    if title.endswith(("rehearsal", "practice")):
        return "open to the public" in content.description.casefold()
    if _COLLEGE_TEAM.match(title):
        return _LOCAL_VENUE.match(content.venue or "") is not None
    return True


async def collect_localist(
    client: httpx.AsyncClient,
    *,
    window_start: datetime,
    window_end: datetime,
    url: str = GSU_FEED_URL,
) -> SourceCollection:
    data = await fetch_bytes(client, url)
    parsed = parse_calendar_events(data)
    parsed.events = [event for event in parsed.events if _include_localist_event(event)]
    return parsed


LIBRARY_URLS = {
    "dekalb": "https://events.dekalblibrary.org",
    "gwinnettpl": "https://gwinnettpl.libnet.info",
}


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
    payload = json.dumps(filters, separators=(",", ":")).encode()
    return {"data": base64.b64encode(payload).decode()}


async def collect_communico(
    client: httpx.AsyncClient,
    *,
    window_start: datetime,
    window_end: datetime,
    library: str,
) -> SourceCollection:
    base = LIBRARY_URLS[library]
    locations = await fetch_bytes(client, f"https://api.communico.co/v1/{library}/locations")
    branches = {str(location["id"]): str(location["name"]) for location in json.loads(locations)}
    result = SourceCollection()
    for location_id, name in {"all": "All locations", **branches}.items():
        await asyncio.sleep(1)
        with result.issue_if_fails(name):
            data = await fetch_bytes(client, f"{base}/feeds", params=_feed_params(location_id))
            parsed = parse_calendar_events(data, communico_base=base)
            result.records_seen += parsed.records_seen
            result.issues.extend(issue for issue in parsed.issues if issue not in result.issues)
            result.events.extend(parsed.events)
    return result
