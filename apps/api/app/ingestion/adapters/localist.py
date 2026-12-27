import re
from datetime import datetime

import httpx

from app.ingestion.adapters.parsing import calendar_events, fetch_bytes, parse_calendar_events
from app.ingestion.records import ParsedEvent, SourceCollection

FEED_URL = "https://calendar.gsu.edu/calendar/1.ics"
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
    parsed = parse_calendar_events(calendar_events(await fetch_bytes(client, url)))
    parsed.events = [event for event in parsed.events if _discovery_event(event)]
    return parsed
