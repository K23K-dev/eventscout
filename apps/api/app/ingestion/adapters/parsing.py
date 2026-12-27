import asyncio
import re
from datetime import date, datetime, time, timedelta
from html import unescape
from typing import Literal
from urllib.parse import urljoin

import httpx
from bs4 import BeautifulSoup, Tag
from dateutil import parser
from dateutil.rrule import MONTHLY, rrule
from icalendar import Calendar, Event
from pydantic import HttpUrl

from app.ingestion.records import ParsedEvent, SourceCollection
from app.models import ATLANTA, EventContent

LocationKind = Literal["in_person", "online", "hybrid", "unknown"]
PriceStatus = Literal["free", "paid", "conditional", "unknown"]

MEMBERS_ONLY = re.compile(r"\bmembers?[- ]only\b", re.I)

_FREE_WORDING = re.compile(r"\b(?:free|no (?:charge|cost|fee)|complimentary)\b", re.I)
_FREE_PHRASE = re.compile(
    r"\b(?:free (?:admission|event)"
    r"|(?:admission|event|program|registration|tickets?|workshop) (?:is|are|will be) free)\b",
    re.I,
)


def text(value: object, selector: str | None = None) -> str:
    if selector is not None and isinstance(value, Tag):
        value = value.select_one(selector)
    if isinstance(value, str):
        value = BeautifulSoup(value, "html.parser")
    if not isinstance(value, Tag):
        return ""
    return " ".join(unescape(value.get_text(" ", strip=True)).split())


def location_kind(venue: str | None) -> LocationKind:
    place = (venue or "").strip().casefold()
    if place in {"", "tba", "tbd", "related link"}:
        return "unknown"
    if "hybrid" in place:
        return "hybrid"
    if place.startswith(("online", "virtual", "zoom", "webinar", "microsoft teams")):
        return "online"
    if any(word in place for word in ("online", "virtual", "zoom", "webinar")):
        return "unknown"
    return "in_person"


def cost_price(cost: str | None) -> tuple[PriceStatus, str | None]:
    cost = " ".join((cost or "").split())
    value = cost.casefold()
    bare = value.strip(" .!")
    if not bare or bare in {"n/a", "na", "unknown", "tbd", "tba"}:
        return "unknown", None
    amounts = [float(amount) for amount in re.findall(r"\$\s*(\d+(?:\.\d{1,2})?)", value)]
    if not amounts and re.fullmatch(r"\d+(?:\.\d{1,2})?", bare):
        amounts = [float(bare)]
    free = _FREE_WORDING.search(value) is not None
    if any(amount > 0 for amount in amounts):
        return ("conditional" if free or 0 in amounts else "paid"), cost
    if free or amounts:
        qualified = re.search(
            r"\b(?:for|with|members?|students?|donations?|suggested|varies|except)\b", value
        )
        return ("conditional" if qualified else "free"), cost
    if re.search(r"\b(?:varies|donations?|members?|included (?:in|with))\b", value):
        return "conditional", cost
    return "unknown", cost


def described_price(description: str) -> tuple[PriceStatus, str | None]:
    if match := _FREE_PHRASE.search(description):
        return "free", match[0]
    return "unknown", None


def image_url(value: object, base: str = "") -> str | None:
    if isinstance(value, dict):
        value = value.get("url")
    if not isinstance(value, str) or not value.strip():
        return None
    url = urljoin(base, value.strip())
    return url if url.startswith("https://") else None


def local_time(value: str) -> datetime:
    return parser.parse(value).replace(tzinfo=ATLANTA)


def months(start: datetime, end: datetime) -> list[date]:
    first = start.astimezone(ATLANTA).date().replace(day=1)
    last = end.astimezone(ATLANTA).date()
    return [day.date() for day in rrule(MONTHLY, dtstart=first, until=last)]


async def fetch_bytes(
    client: httpx.AsyncClient, url: str, *, params: dict[str, str] | None = None
) -> bytes:
    async def get() -> httpx.Response:
        async with asyncio.timeout(60):
            return await client.get(url, params=params)

    try:
        response = await get()
    except (httpx.ReadTimeout, TimeoutError):
        await asyncio.sleep(1)
        response = await get()
    response.raise_for_status()
    return response.content


async def fetch_pages(client: httpx.AsyncClient, urls: list[str]) -> list[bytes | BaseException]:
    semaphore = asyncio.Semaphore(2)

    async def fetch(url: str) -> bytes:
        async with semaphore:
            await asyncio.sleep(0.5)
            return await fetch_bytes(client, url)

    return await asyncio.gather(*(fetch(url) for url in urls), return_exceptions=True)


def calendar_text(event: Event, key: str) -> str:
    value = event.get(key)
    if isinstance(value, list):
        raise ValueError(f"Repeated {key} property")
    return str(value).strip() if value is not None else ""


def _calendar_date(event: Event, key: str) -> date | None:
    value: object = event.decoded(key) if key in event else None
    return value if isinstance(value, date) else None


def _calendar_categories(event: Event) -> list[str]:
    categories = event.get("CATEGORIES")
    groups = categories if isinstance(categories, list) else [categories] if categories else []
    return sorted({str(value).strip() for group in groups for value in group.cats if str(value)})


def _calendar_event(event: Event, communico_base: str | None) -> ParsedEvent:
    uid = calendar_text(event, "UID") if communico_base else None
    starts = _calendar_date(event, "DTSTART")
    ends = _calendar_date(event, "DTEND")
    if starts is None:
        raise ValueError("Missing DTSTART")
    venue = calendar_text(event, "LOCATION")
    if communico_base:
        venue = venue.strip(" -")
        # Communico also represents all-day events as midnight through 23:59.
        if (
            isinstance(starts, datetime)
            and isinstance(ends, datetime)
            and starts.astimezone(ATLANTA).time() == time.min
            and ends.astimezone(ATLANTA).time() == time(23, 59)
        ):
            starts = starts.astimezone(ATLANTA).date()
            ends = ends.astimezone(ATLANTA).date() + timedelta(days=1)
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
        tags=_calendar_categories(event),
        source_url=HttpUrl(
            f"{communico_base}/event/{uid}" if communico_base else calendar_text(event, "URL")
        ),
        status="cancelled" if status == "CANCELLED" else "scheduled",
    )
    return ParsedEvent(uid if uid is not None else calendar_text(event, "UID"), content)


def calendar_events(data: bytes) -> list[Event]:
    try:
        calendar = Calendar.from_ical(data)
    except (ValueError, TypeError) as exc:
        raise ValueError("Publisher returned invalid iCalendar data") from exc
    return [part for part in calendar.walk("VEVENT") if isinstance(part, Event)]


def parse_calendar_events(
    components: list[Event], *, communico_base: str | None = None
) -> SourceCollection:
    result = SourceCollection(records_seen=len(components))
    for part in components:
        with result.issue_if_fails(str(part.get("UID", "")) or None):
            if any(key in part for key in ("RRULE", "RDATE", "EXDATE", "RECURRENCE-ID")):
                raise ValueError("Unexpanded calendar recurrence is unsupported")
            result.events.append(_calendar_event(part, communico_base))
    return result
