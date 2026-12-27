from datetime import datetime, time
from html import unescape

import httpx
from bs4 import BeautifulSoup, Tag
from pydantic import BaseModel, Field, HttpUrl, JsonValue, TypeAdapter

from app.calendars.parsing import cost_price, fetch_bytes, image_url, text
from app.calendars.records import ParsedEvent, SourceCollection
from app.models import ATLANTA, EventContent, LocationKind, PriceStatus

_CALENDAR_URL = "https://www.trumba.com/calendars/emory-events"
FEED_URL = f"{_CALENDAR_URL}.json"
_JSON_EVENTS = TypeAdapter(list[dict[str, JsonValue]])
_LOCATION_TYPES: dict[str, LocationKind] = {
    "In-Person": "in_person",
    "Online": "online",
    "Hybrid": "hybrid",
}


class _CustomField(BaseModel):
    label: str
    value: str


class _Event(BaseModel):
    eventID: int
    title: str
    description: str = ""
    startDateTime: str
    endDateTime: str
    startTimeZoneOffset: str
    endTimeZoneOffset: str
    allDay: bool
    canceled: bool
    requiresPayment: bool = False
    location: str = ""
    locationType: str = ""
    signUpUrl: str = ""
    customFields: list[_CustomField] = Field(default_factory=list)


def _url(value: str) -> HttpUrl:
    if "<" in value:
        anchor = BeautifulSoup(value, "html.parser").find("a")
        value = str(anchor.get("href")) if isinstance(anchor, Tag) else ""
    return HttpUrl(unescape(value.strip()))


def _price(cost: str, payment_required: bool, description: str) -> tuple[PriceStatus, str | None]:
    if payment_required:
        return "paid", cost or "Payment required by the registration provider"
    return cost_price(cost, description)


def _parse_item(raw: dict[str, JsonValue]) -> ParsedEvent:
    event = _Event.model_validate(raw)
    fields = {field.label.casefold().strip(): field.value for field in event.customFields}
    description = text(event.description)

    begins = datetime.fromisoformat(event.startDateTime + event.startTimeZoneOffset)
    finishes = datetime.fromisoformat(event.endDateTime + event.endTimeZoneOffset)

    starts_at = ends_at = None
    start_date = end_date = None
    if event.allDay:
        local_start = begins.astimezone(ATLANTA)
        local_end = finishes.astimezone(ATLANTA)
        both_midnight = local_start.time() == time.min and local_end.time() == time.min
        if not both_midnight or finishes == begins:
            raise ValueError("All-day events need distinct midnight date boundaries")

        start_date = local_start.date()
        end_date = local_end.date()
    else:
        starts_at = begins
        ends_at = finishes if finishes != begins else None

    registration = event.signUpUrl or fields.get("registration / r.s.v.p. link", "")
    price_status, price_details = _price(
        text(fields.get("cost", "")), event.requiresPayment, description
    )

    def labels(*keys: str) -> list[str]:
        values = (text(fields[key]) for key in keys if key in fields)
        return [label for value in values for label in value.split(",")]

    content = EventContent(
        title=text(event.title),
        description=description,
        starts_at=starts_at,
        ends_at=ends_at,
        all_day=event.allDay,
        start_date=start_date,
        end_date=end_date,
        venue=text(event.location),
        location_kind=_LOCATION_TYPES.get(event.locationType, "unknown"),
        price_status=price_status,
        price_details=price_details,
        audience=labels("event open to", "intended audience"),
        tags=labels("university event topic", "event type", "economics event type", "type of art"),
        source_url=HttpUrl(f"{_CALENDAR_URL}?eventid={event.eventID}"),
        registration_url=_url(registration) if registration else None,
        status="cancelled" if event.canceled else "scheduled",
    )
    return ParsedEvent(
        str(event.eventID),
        content,
        image_url=image_url(raw.get("detailImage") or raw.get("eventImage")),
    )


async def collect(
    client: httpx.AsyncClient, *, window_start: datetime, window_end: datetime
) -> SourceCollection:
    start = window_start.astimezone(ATLANTA).date()
    params = {
        "startdate": f"{start:%Y%m%d}",
        "days": str((window_end.astimezone(ATLANTA).date() - start).days + 1),
        "previousweeks": "0",
        "events": "1000",
    }
    data = await fetch_bytes(client, FEED_URL, params=params)
    records = _JSON_EVENTS.validate_json(data)
    result = SourceCollection(records_seen=len(records))
    for raw in records:
        event_id = str(raw["eventID"]) if "eventID" in raw else None
        with result.issue_if_fails(event_id):
            result.events.append(_parse_item(raw))
    return result
