import re
from datetime import date, datetime
from urllib.parse import urljoin, urlsplit

import httpx
from bs4 import BeautifulSoup, Tag
from pydantic import HttpUrl

from app.calendars.parsing import fetch_bytes, local_time, location_kind, months, text
from app.calendars.records import ParsedEvent, SourceCollection
from app.models import EventContent

TREES_URL = "https://www.treesatlanta.org/get-involved/events/"


def _tree_event(card: Tag, month: date) -> ParsedEvent:
    anchor = card.find_parent("a", href=True)
    if anchor is None:
        raise ValueError("Missing event URL")
    url = urljoin(TREES_URL, str(anchor["href"]))
    event_id = re.search(r"-([a-zA-Z0-9]{18})/?$", urlsplit(url).path)
    if event_id is None:
        raise ValueError("Unrecognized Trees Atlanta event identity")

    parts = text(card, ".time-place").split("|")
    if len(parts) not in (2, 3):
        raise ValueError("Unrecognized event date and venue")
    date_text, time_text = (part.strip() for part in parts[:2])
    venue = parts[2].strip() if len(parts) == 3 else None

    start, _, end = time_text.partition("-")
    if not any(character.isdigit() for character in start):
        raise ValueError("Missing explicit start time")
    begins = local_time(f"{date_text} {month.year} {start}")
    finishes = local_time(f"{date_text} {month.year} {end}") if end.strip() else None
    if begins.month != month.month:
        raise ValueError("Calendar ignored its month filter")

    tags = [
        name
        for name in ("education", "volunteer", "community")
        if card.select_one(f".circle.{name}") is not None
    ]

    content = EventContent(
        title=text(card, "h3"),
        description=text(card, "p"),
        starts_at=begins,
        ends_at=finishes,
        venue=venue,
        location_kind=location_kind(venue),
        tags=tags,
        source_url=HttpUrl(url),
    )
    return ParsedEvent(event_id[1], content)


async def collect_trees(
    client: httpx.AsyncClient, *, window_start: datetime, window_end: datetime
) -> SourceCollection:
    result = SourceCollection()
    for month in months(window_start, window_end):
        feed_url = f"{TREES_URL}?month={month:%Y%m}"
        with result.issue_if_fails(f"{month:%B %Y}"):
            data = await fetch_bytes(client, feed_url)
            _parse_month(data, month, result)
    return result


def _parse_month(data: bytes, month: date, result: SourceCollection) -> None:
    document = BeautifulSoup(data, "html.parser")
    cards = document.select(".event")
    result.records_seen += len(cards)

    if document.select_one("#paginate") is not None:
        result.issues.append("Monthly calendar unexpectedly paginated")

    for card in cards:
        if "online store closes" in text(card, "h3").casefold():
            continue
        with result.issue_if_fails(None):
            result.events.append(_tree_event(card, month))
