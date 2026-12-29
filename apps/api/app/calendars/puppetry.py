import asyncio
import re
from datetime import datetime
from urllib.parse import urljoin, urlsplit

import httpx
from bs4 import BeautifulSoup, Tag
from pydantic import HttpUrl

from app.calendars.parsing import fetch_bytes, image_url, months, text
from app.calendars.records import ParsedEvent, SourceCollection
from app.models import ATLANTA, EventContent

CALENDAR_URL = "https://puppet.org/calendar"
ACTIVITIES = {"Puppet Shows", "Special Events", "Workshops & Classes"}


async def collect(client: httpx.AsyncClient, *, window_start: datetime, window_end: datetime) -> SourceCollection:
    result = SourceCollection()

    for index, month in enumerate(months(window_start, window_end)):
        if index:
            await asyncio.sleep(30)

        day = f"{month:%Y-%m-%d}"
        feed_url = (
            f"{CALENDAR_URL}?display=month&month={day}&day={day}"
            "&audience=all&eventType=all&timeOfDay=all&accessibility=all"
        )

        with result.issue_if_fails(f"{month:%B %Y}"):
            parse_month(await fetch_bytes(client, feed_url), result)

    return result


def parse_month(html: bytes, result: SourceCollection) -> None:
    cards = BeautifulSoup(html, "html.parser").select("article.calendar-event-popover")
    result.records_seen += len(cards)

    for card in cards:
        if text(card, ".calendar-event-popover__type") not in ACTIVITIES:
            continue

        with result.issue_if_fails(text(card, "h3") or None):
            result.events.append(performance(card))


def performance(card: Tag) -> ParsedEvent:
    booking = link(card, "a.calendar-event-popover__primary[href]")
    booking_id = re.fullmatch(r"/Booking/([A-Za-z0-9]{16,80})/?", urlsplit(booking).path)
    if booking_id is None:
        raise ValueError("Missing stable published booking identity")

    program = link(card, "a.calendar-event-popover__secondary[href]")
    published = text(card, ".calendar-event-popover__date")
    starts_at = datetime.strptime(published, "%A, %B %d, %Y at %I:%M %p").replace(tzinfo=ATLANTA)
    summary = text(card, ".calendar-event-popover__summary")
    picture = card.select_one("img")

    content = EventContent(
        title=text(card, "h3"),
        description=f"Program dates: {summary}" if summary else "",
        starts_at=starts_at,
        venue="Center for Puppetry Arts, 1404 Spring Street NW, Atlanta, GA 30309",
        location_kind="in_person",
        tags=[text(card, ".calendar-event-popover__type")],
        source_url=HttpUrl(program),
        registration_url=HttpUrl(booking),
    )

    return ParsedEvent(
        booking_id[1],
        content,
        image_url=image_url(picture.get("src") if picture else None, CALENDAR_URL),
        source_url_is_collection=True,
    )


def link(card: Tag, selector: str) -> str:
    anchor = card.select_one(selector)
    if anchor is None or not isinstance(href := anchor.get("href"), str):
        raise ValueError("Missing published performance link")
    return urljoin(CALENDAR_URL, href)
