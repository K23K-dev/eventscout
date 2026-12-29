import asyncio
import json
import re
from datetime import UTC, datetime, timedelta
from html import unescape
from itertools import chain
from typing import Any
from urllib.parse import urljoin, urlsplit

import httpx
from pydantic import HttpUrl

from app.calendars.parsing import (
    MEMBERS_ONLY,
    cost_price,
    fetch_bytes,
    image_url,
    location_kind,
    text,
)
from app.calendars.records import ParsedEvent, SourceCollection, issue_message
from app.models import ATLANTA, EventContent

TICKET_WORDS = ("eventbrite", "freshtix", "ticket", "register", "rsvp")
SELF_GUIDED = re.compile(r"\bself[ -]guided\b", re.IGNORECASE)
OPEN_ENDED = re.compile(r"\b(?:any day|any time|at your own pace)\b", re.IGNORECASE)
ARTSATL_WEEKLY_SERIES = {"uptown-market-atlanta-2"}
ARTSATL_EXCLUDED_SERIES = {
    "rudolph-the-red-nosed-reindeer-3",
    "attend-inner-views-art-exhibition",
}


async def collect(
    client: httpx.AsyncClient,
    *,
    api_url: str,
    window_start: datetime,
    window_end: datetime,
    crawl_delay: float = 1,
    excluded_cities: set[str] | None = None,
) -> SourceCollection:
    if excluded_cities is None:
        excluded_cities = set()

    result = SourceCollection()
    params = {
        "per_page": "50",
        "status": "publish",
        "starts_before": window_end.astimezone(ATLANTA).strftime("%Y-%m-%d %H:%M:%S"),
        "ends_after": window_start.astimezone(ATLANTA).strftime("%Y-%m-%d %H:%M:%S"),
        "strict_dates": "true",
    }

    for page in range(1, 101):
        if page > 1 and crawl_delay > 0:
            await asyncio.sleep(crawl_delay)

        try:
            payload = await fetch_bytes(client, api_url, params={**params, "page": str(page)})
            response = json.loads(payload)
            if not isinstance(response, dict) or not isinstance(response.get("events"), list):
                raise ValueError("Expected a calendar page with an events list")

            events = response["events"]
            pages = int(response["total_pages"])
        except (httpx.HTTPError, TimeoutError, ValueError, TypeError, KeyError) as exc:
            result.issues.append(f"Calendar page {page} failed: {issue_message(exc)}")
            break

        result.records_seen += len(events)
        for item in events:
            if not isinstance(item, dict):
                result.issues.append("Expected an event object")
                continue

            venue = item.get("venue")
            city = text(venue.get("city")).casefold() if isinstance(venue, dict) else ""
            description = text(item.get("description"))
            title = str(item.get("title", ""))

            if SELF_GUIDED.search(title) and OPEN_ENDED.search(description):
                continue
            if str(item.get("slug", "")) in ARTSATL_EXCLUDED_SERIES or city in excluded_cities:
                continue

            with result.issue_if_fails(str(item.get("id", ""))):
                result.events.append(parse_event(item, api_url, description))

        if page >= pages:
            break
    else:
        result.issues.append("Calendar exceeded the 100-page limit")

    return result


def parse_event(event: dict[str, Any], base_url: str, description: str) -> ParsedEvent:
    identity = event.get("id")
    if not isinstance(identity, int):
        raise ValueError("Missing stable event ID")

    source_url = resolve_url(event.get("url"), base_url)
    title = text(event.get("title"))

    all_day = event.get("all_day") is True
    starts_at = ends_at = None
    start_date = end_date = None

    if all_day:
        start_date = datetime.fromisoformat(str(event.get("start_date"))).date()
        end_date = datetime.fromisoformat(str(event.get("end_date"))).date() + timedelta(days=1)
    else:
        starts_at = utc(event.get("utc_start_date"))
        ends_at = utc(event.get("utc_end_date"))

        weekly_series = str(event.get("slug")) in ARTSATL_WEEKLY_SERIES
        if ends_at == starts_at or (weekly_series and ends_at - starts_at > timedelta(days=7)):
            ends_at = None

    location = venue_address(event.get("venue"))
    website = event.get("website")
    registration = None
    if isinstance(website, str) and any(word in website.casefold() for word in TICKET_WORDS):
        registration = resolve_url(website, str(source_url))

    price_status, price_details = cost_price(text(event.get("cost")))
    labels = chain(event.get("categories", []), event.get("tags", []))
    tags = [text(item.get("name")) for item in labels if isinstance(item, dict)]
    audience = ["Members only"] if MEMBERS_ONLY.search(title) else []

    content = EventContent(
        title=title,
        description=description,
        starts_at=starts_at,
        ends_at=ends_at,
        all_day=all_day,
        start_date=start_date,
        end_date=end_date,
        venue=location,
        location_kind=location_kind(location),
        price_status=price_status,
        price_details=price_details,
        audience=audience,
        tags=tags,
        source_url=source_url,
        registration_url=registration,
    )

    image = event.get("image")
    sizes = image.get("sizes", {}) if isinstance(image, dict) else {}
    picture = image_url(sizes.get("medium_large") or image)

    return ParsedEvent(str(identity), content, image_url=picture)


def resolve_url(value: object, base: str) -> HttpUrl | None:
    if not isinstance(value, str) or not value.strip():
        return None
    url = urljoin(base, unescape(value))
    return HttpUrl(url) if urlsplit(url).scheme in {"http", "https"} else None


def utc(value: object) -> datetime:
    if not isinstance(value, str) or not re.search(r"[ Tt]\d{2}", value):
        raise ValueError("Expected a UTC timestamp with an explicit time")
    parsed = datetime.fromisoformat(value)
    return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)


def venue_address(venue: object) -> str:
    if not isinstance(venue, dict):
        return ""

    parts: list[str] = []
    for field in ("venue", "address", "city", "state", "zip"):
        part = text(venue.get(field))
        if part and part not in parts:
            parts.append(part)

    return ", ".join(parts)
