import asyncio
import json
import re
from datetime import UTC, datetime, timedelta
from html import unescape
from typing import Any
from urllib.parse import urljoin, urlsplit

import httpx
from pydantic import HttpUrl

from app.ingestion.adapters.http import fetch_bytes
from app.ingestion.adapters.parsing import (
    MEMBERS_ONLY,
    cost_price,
    image_url,
    location_kind,
    text,
)
from app.ingestion.records import ParsedEvent, ParseIssue, SourceCollection, issue_message
from app.models import ATLANTA, EventContent

_TICKET_WORDS = ("eventbrite", "freshtix", "ticket", "register", "rsvp")
_ARTSATL_WEEKLY_SERIES = {"uptown-market-atlanta-2"}
_ARTSATL_EXCLUDED_SERIES = {
    "rudolph-the-red-nosed-reindeer-3",
    "attend-inner-views-art-exhibition",
}


def _url(value: object, base: str) -> HttpUrl | None:
    if not isinstance(value, str) or not value.strip():
        return None
    url = urljoin(base, unescape(value))
    return HttpUrl(url) if urlsplit(url).scheme in {"http", "https"} else None


def _utc(value: object) -> datetime:
    parsed = datetime.fromisoformat(str(value))
    return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)


def _parse(event: dict[str, Any], base_url: str) -> ParsedEvent:
    identity = event.get("id")
    if not isinstance(identity, int):
        raise ValueError("Missing stable event ID")
    source_url = _url(event.get("url"), base_url)
    if source_url is None:
        raise ValueError("Missing event detail URL")
    title = text(event.get("title"))
    description = text(event.get("description"))
    all_day = event.get("all_day") is True
    starts_at = ends_at = None
    start_date = end_date = None
    if all_day:
        start_date = datetime.fromisoformat(str(event.get("start_date"))).date()
        end_date = datetime.fromisoformat(str(event.get("end_date"))).date() + timedelta(days=1)
    else:
        starts_at = _utc(event.get("utc_start_date"))
        ends_at = _utc(event.get("utc_end_date"))
        if ends_at == starts_at or (
            str(event.get("slug")) in _ARTSATL_WEEKLY_SERIES
            and ends_at - starts_at > timedelta(days=7)
        ):
            ends_at = None
    venues = event.get("venue")
    venue = venues if isinstance(venues, dict) else {}
    location = ", ".join(
        dict.fromkeys(
            value
            for field in ("venue", "address", "city", "state", "zip")
            if (value := text(venue.get(field)))
        )
    )
    website = event.get("website")
    registration = (
        _url(website, str(source_url))
        if isinstance(website, str) and any(word in website.casefold() for word in _TICKET_WORDS)
        else None
    )
    price_status, price_details = cost_price(text(event.get("cost")))
    tags = [
        label
        for field in ("categories", "tags")
        for item in event.get(field, [])
        if isinstance(item, dict) and (label := text(item.get("name")))
    ]
    audience = ["Members only"] if MEMBERS_ONLY.search(title) else []
    modified = event.get("modified_utc")
    revision = (
        _utc(modified) if isinstance(modified, str) and not modified.startswith("0000-") else None
    )
    content = EventContent(
        title=title,
        description=description,
        starts_at=starts_at,
        ends_at=ends_at,
        all_day=all_day,
        start_date=start_date,
        end_date=end_date,
        venue=location or None,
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
    return ParsedEvent(str(identity), content, revision, image_url=picture)


async def collect(
    client: httpx.AsyncClient,
    *,
    api_url: str,
    window_start: datetime,
    window_end: datetime,
    crawl_delay: float = 1,
    excluded_cities: frozenset[str] = frozenset(),
) -> SourceCollection:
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
            response = json.loads(
                await fetch_bytes(client, api_url, params={**params, "page": str(page)})
            )
            events = response["events"]
            pages = int(response["total_pages"])
        except (httpx.HTTPError, TimeoutError, ValueError, TypeError, KeyError) as exc:
            result.issues.append(
                ParseIssue(None, f"Calendar page {page} failed: {issue_message(exc)}")
            )
            break
        result.records_seen += len(events)
        for item in events:
            if not isinstance(item, dict):
                result.issues.append(ParseIssue(None, "Expected an event object"))
                continue
            venue = item.get("venue")
            city = text(venue.get("city")).casefold() if isinstance(venue, dict) else ""
            description = text(item.get("description"))
            evergreen = re.search(
                r"\bself[ -]guided\b", str(item.get("title", "")), re.I
            ) and re.search(r"\b(?:any day|any time|at your own pace)\b", description, re.I)
            excluded = str(item.get("slug", "")) in _ARTSATL_EXCLUDED_SERIES
            if excluded or city in excluded_cities or evergreen:
                continue
            with result.issue_if_fails(str(item.get("id", ""))):
                result.events.append(_parse(item, api_url))
        if page >= pages:
            break
    else:
        result.issues.append(ParseIssue(None, "Calendar exceeded the 100-page limit"))
    return result
