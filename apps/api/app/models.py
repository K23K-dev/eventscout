# Define the shared format for calendar sources and events across EventScout

import hashlib
import re
from datetime import UTC, date, datetime, time, timedelta
from typing import Annotated, Any, Literal, Self
from zoneinfo import ZoneInfo

import orjson
from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    HttpUrl,
    model_validator,
)

ATLANTA = ZoneInfo("America/New_York")


# Trim labels, drop blanks and duplicates, and sort them for consistent hashing
def normalize_labels(labels: list[str]) -> list[str]:
    return sorted({label.strip() for label in labels if label.strip()})


UtcDatetime = Annotated[AwareDatetime, AfterValidator(lambda value: value.astimezone(UTC))]
OptionalText = Annotated[str | None, AfterValidator(lambda value: value or None)]
Labels = Annotated[list[str], AfterValidator(normalize_labels)]
LocationKind = Literal["in_person", "online", "hybrid", "unknown"]
PriceStatus = Literal["free", "paid", "conditional", "unknown"]
Region = Literal["gt", "atlanta"]

Topic = Literal[
    "music",
    "theater",
    "dance",
    "comedy",
    "film",
    "visual art",
    "books and writing",
    "talks and lectures",
    "classes and workshops",
    "technology",
    "science",
    "business and networking",
    "careers",
    "sports",
    "fitness and wellness",
    "outdoors and nature",
    "volunteering",
    "family and kids",
    "food and drink",
    "community and culture",
    "faith",
    "student life",
    "health",
]


class FrozenModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", str_strip_whitespace=True)


class SourceInput(FrozenModel):
    slug: str
    publisher: str
    url: str


class EventContent(FrozenModel):
    title: str = Field(min_length=1)
    description: str = ""
    starts_at: UtcDatetime | None = None
    ends_at: UtcDatetime | None = None
    all_day: bool = False
    start_date: date | None = None
    end_date: date | None = None
    timezone: str = ATLANTA.key
    venue: OptionalText = None
    location_kind: LocationKind = "unknown"
    region: Region = "atlanta"
    price_status: PriceStatus = "unknown"
    price_details: OptionalText = None
    audience: Labels = Field(default_factory=list)
    tags: Labels = Field(default_factory=list)
    source_url: HttpUrl
    registration_url: HttpUrl | None = None
    status: Literal["scheduled", "cancelled"] = "scheduled"

    # Mark an event as cancelled if its title starts with 'Cancelled' or 'Canceled'
    @model_validator(mode="before")
    @classmethod
    def cancelled_title(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data

        title = data.get("title", "")
        if isinstance(title, str) and re.match(
            r"[\s*(\[]*(?:cancelled|canceled)\b", title, re.IGNORECASE
        ):
            return {**data, "status": "cancelled"}
        return data

    # Check that each event uses the right time fields and ends after it starts
    @model_validator(mode="after")
    def validate_event_time(self) -> Self:
        if self.all_day:
            start, end = self.start_date, self.end_date  # The end date is exclusive
            if start is None or self.starts_at is not None or self.ends_at is not None:
                raise ValueError("all-day events need start_date and cannot have timestamps")
        else:
            start, end = self.starts_at, self.ends_at  # Use UTC timestamps
            if self.start_date is not None or self.end_date is not None:
                raise ValueError("timed events cannot have all-day dates")

        if end is not None and (start is None or end <= start):  # Both end fields are optional
            raise ValueError("an end requires a start and must be later")

        return self

    # Check for room-related words in the venue to help distinguish similar listings
    @property
    def has_room(self) -> bool:
        if not self.venue:
            return False

        match = re.search(
            r"\b(?:room|rm|suite|ste|unit|floor|level|studio|lab)\b", self.venue, re.IGNORECASE
        )
        return match is not None

    # Hash the normalized fields so ingestion can skip rewriting unchanged events
    def content_hash(self) -> str:
        content = orjson.dumps(self.model_dump(mode="json"), option=orjson.OPT_SORT_KEYS)
        return hashlib.sha256(content).hexdigest()

    # Return the event's start and end for time filtering, or None if the start is missing
    def bounds(self) -> tuple[datetime, datetime] | None:
        if self.start_date is not None:
            zone = ZoneInfo(self.timezone)
            end = self.end_date or self.start_date + timedelta(days=1)  # Default to one day
            return (
                datetime.combine(self.start_date, time.min, zone),
                datetime.combine(end, time.min, zone),
            )
        if self.starts_at is None:
            return None
        return self.starts_at, self.ends_at or self.starts_at  # No end means a point event
