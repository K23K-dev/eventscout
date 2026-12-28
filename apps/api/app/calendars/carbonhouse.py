import json
import re
from collections.abc import Iterator
from datetime import date, datetime, timedelta
from html import unescape
from typing import Any
from urllib.parse import urljoin

import httpx
from bs4 import BeautifulSoup, Tag
from pydantic import HttpUrl

from app.calendars.parsing import (
    cost_price,
    described_price,
    fetch_bytes,
    fetch_pages,
    image_url,
    local_time,
    months,
    text,
)
from app.calendars.records import ParsedEvent, SourceCollection
from app.models import ATLANTA, EventContent

EVENT_TYPES = ("Event", "MusicEvent", "SportsEvent")
UNCONFIRMED_TIME = re.compile(r"\bat\s+(?:TBA|TBD)\b", re.IGNORECASE)
SHOWING_DATETIME = re.compile(
    r"[A-Za-z]+\s+\d{1,2}\s+\d{4}\s+at\s+\d{1,2}:\d{2}\s*[AP]M",
    re.IGNORECASE,
)
EXPLICIT_TIME = re.compile(r"\d{1,2}(?::\d{2}|\s*[AP]M)", re.IGNORECASE)
CANCELLED = re.compile(r"cancel(?:led|ed)[.!]?", re.IGNORECASE)


def resolve_url(value: object, base: str) -> HttpUrl:
    return HttpUrl(urljoin(base, unescape(str(value))))


def event_schema(soup: BeautifulSoup) -> dict[str, Any]:
    for script in soup.select('script[type="application/ld+json"]'):
        try:
            data = json.loads(script.get_text())
        except ValueError:
            continue
        items = data if isinstance(data, list) else [data]
        for item in items:
            if isinstance(item, dict) and item.get("@type") in EVENT_TYPES:
                return item
    return {}


def showing_start(showing: Tag) -> datetime | None:
    for anchor in showing.select("[title]"):
        title = str(anchor.get("title", ""))
        if UNCONFIRMED_TIME.search(title):
            return None
        if match := SHOWING_DATETIME.search(title):
            return local_time(match[0])
    month, day, year, hour = (
        text(showing, f".m-date__{part}") for part in ("month", "day", "year", "hour")
    )
    if not all((month, day, year)) or not EXPLICIT_TIME.search(hour):
        raise ValueError("Missing explicit showing date or time")
    return local_time(f"{month} {day} {year} {hour}")


def showing_end(schema: dict[str, Any], starts_at: datetime) -> datetime | None:
    start, end = schema.get("startDate"), schema.get("endDate")
    if not isinstance(start, str) or not isinstance(end, str):
        return None
    begins, finishes = datetime.fromisoformat(start), datetime.fromisoformat(end)
    if begins.tzinfo is None or finishes.tzinfo is None or begins != starts_at:
        return None
    duration = finishes - begins
    return finishes if timedelta(0) < duration <= timedelta(days=1) else None


def parse_detail(html: bytes, url: str, default_venue: str, result: SourceCollection) -> None:
    soup = BeautifulSoup(html, "html.parser")
    title = text(soup, "h1")
    schema = event_schema(soup)
    description = text(soup, ".event_description") or text(schema.get("description"))

    venue = default_venue
    cost = ""
    for item in soup.select("li.item"):
        label = text(item, ".label")
        if label.casefold() == "venue":
            venue = text(item).removeprefix(label).strip() or venue
        elif label.casefold() in {"ticket prices", "ticket price", "price"}:
            cost = text(item).removeprefix(label).strip()

    price_status, price_details = cost_price(cost) if cost else described_price(description)
    showings = soup.select("[data-showing-id], [id^='showing_']")
    performer = schema.get("performer")
    is_sports_team = isinstance(performer, dict) and performer.get("@type") == "SportsTeam"
    event_cancelled = schema.get("eventStatus") == "https://schema.org/EventCancelled"
    picture = image_url(schema.get("image"))

    result.records_seen += len(showings)
    for showing in showings:
        element_id = str(showing.get("id", "")).removeprefix("showing_")
        showing_id = str(showing.get("data-showing-id") or element_id)
        with result.issue_if_fails(f"{url} showing {showing_id}"):
            if not showing_id.isdigit():
                raise ValueError("Missing stable showing ID")

            starts_at = showing_start(showing)
            if starts_at is None:
                continue
            ends_at = showing_end(schema, starts_at) if len(showings) == 1 else None

            ticket = showing.select_one("a.tickets[href]")
            cancelled = event_cancelled or any(
                CANCELLED.fullmatch(label) for label in showing.stripped_strings
            )

            content = EventContent(
                title=title,
                description=description,
                starts_at=starts_at,
                ends_at=ends_at,
                venue=venue,
                location_kind="in_person",
                price_status=price_status,
                price_details=price_details,
                tags=["Sports" if is_sports_team else "Live performance"],
                source_url=HttpUrl(url),
                registration_url=resolve_url(ticket.get("href"), url) if ticket else None,
                status="cancelled" if cancelled else "scheduled",
            )
            result.events.append(ParsedEvent(f"showing:{showing_id}", content, image_url=picture))


def detail_urls(
    data: bytes,
    origin: str,
    first_day: date,
    last_day: date,
) -> Iterator[str]:
    calendar = json.loads(data)
    if not isinstance(calendar, dict):
        return

    for day, markup in calendar.items():
        event_date = datetime.strptime(day, "%m-%d-%Y").date()
        if not first_day <= event_date <= last_day:
            continue

        document = BeautifulSoup(markup, "html.parser")
        for anchor in document.select("h3 a[href]"):
            detail = resolve_url(anchor.get("href"), origin)
            if "/events/detail/" in (detail.path or ""):
                yield str(detail)


async def collect(
    client: httpx.AsyncClient,
    *,
    calendar_url: str,
    default_venue: str,
    window_start: datetime,
    window_end: datetime,
) -> SourceCollection:
    result = SourceCollection()
    origin = urljoin(calendar_url, "/")
    first_day = window_start.astimezone(ATLANTA).date()
    last_day = window_end.astimezone(ATLANTA).date()

    urls: set[str] = set()
    for month in months(window_start, window_end):
        with result.issue_if_fails(f"{month:%B %Y} calendar"):
            data = await fetch_bytes(
                client,
                f"{origin}events/calendar/{month.year}/{month.month}",
                params={"v": "2", "detail_partial": "events/partials/calendar_detail"},
            )
            urls.update(detail_urls(data, origin, first_day, last_day))

    ordered = sorted(urls)
    pages = await fetch_pages(client, ordered, parse=bytes, delay=0.5)
    for url, page in zip(ordered, pages, strict=True):
        with result.issue_if_fails(url):
            if isinstance(page, BaseException):
                raise page
            parse_detail(page, url, default_venue, result)
    return result
