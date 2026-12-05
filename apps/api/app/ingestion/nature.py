"""Trees Atlanta's public HTML calendar of conservation and volunteering events."""

import re
from datetime import date, datetime
from urllib.parse import urljoin, urlsplit

import httpx
from bs4 import BeautifulSoup, Tag
from pydantic import HttpUrl

from app.ingestion.http import fetch_bytes
from app.ingestion.parsing import local_time, location_kind, months, text
from app.ingestion.records import ParsedEvent, ParseIssue, SourceCollection
from app.storage.models import EventContent

TREES_URL = "https://www.treesatlanta.org/get-involved/events/"


def _tree_event(card: Tag, month: date) -> ParsedEvent:
    anchor = card.find_parent("a", href=True)
    if anchor is None:
        raise ValueError("Missing event URL")
    url = urljoin(TREES_URL, str(anchor["href"]))
    identity = re.search(r"-([a-zA-Z0-9]{18})/?$", urlsplit(url).path)
    if urlsplit(url).hostname != "www.treesatlanta.org" or identity is None:
        raise ValueError("Unrecognized Trees Atlanta event identity")
    parts = text(card, ".time-place").split("|")
    if len(parts) not in (2, 3):
        raise ValueError("Unrecognized event date and venue")
    date_text, time_text = (part.strip() for part in parts[:2])
    venue = parts[2].strip() if len(parts) == 3 else None
    times = re.fullmatch(
        r"(\d{1,2}(?::\d{2})?[ap]m)(?:\s*-\s*(\d{1,2}(?::\d{2})?[ap]m))?", time_text
    )
    if times is None:
        raise ValueError("Missing explicit start time")
    # The requested month supplies the year that the publisher omits in its cards.
    begins = local_time(f"{date_text} {month.year} {times[1]}")
    finishes = local_time(f"{date_text} {month.year} {times[2]}") if times[2] else None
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
    return ParsedEvent(identity[1], content)


async def collect_trees(
    client: httpx.AsyncClient, *, window_start: datetime, window_end: datetime
) -> SourceCollection:
    """Fetch the calendar's visible month filters; each returns that month's full list."""
    result = SourceCollection()
    for month in months(window_start, window_end):
        feed_url = f"{TREES_URL}?month={month:%Y%m}"
        document = BeautifulSoup(await fetch_bytes(client, feed_url), "html.parser")
        cards = document.select(".event")
        result.records_seen += len(cards)
        if document.select_one("#paginate") is not None:
            result.issues.append(ParseIssue(None, "Monthly calendar unexpectedly paginated"))
        for card in cards:
            if "online store closes" not in text(card, "h3").casefold():
                with result.issue_if_fails(None):
                    result.events.append(_tree_event(card, month))
    return result
