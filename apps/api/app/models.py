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
_ROOM = re.compile(r"\b(?:room|rm|suite|ste|unit|floor|level|studio|lab)\b", re.IGNORECASE)


def _normalize_labels(labels: list[str]) -> list[str]:
    return sorted({label.strip() for label in labels if label.strip()})


UtcDatetime = Annotated[AwareDatetime, AfterValidator(lambda value: value.astimezone(UTC))]
OptionalText = Annotated[str | None, AfterValidator(lambda value: value or None)]
Labels = Annotated[list[str], AfterValidator(_normalize_labels)]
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


class _FrozenModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", str_strip_whitespace=True)


class SourceInput(_FrozenModel):
    slug: str
    publisher: str
    url: str


class EventContent(_FrozenModel):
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

    @model_validator(mode="before")
    @classmethod
    def cancelled_title(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        title = str(data.get("title", "")).lstrip(" *[(").casefold()
        if title.startswith(("cancelled", "canceled")):
            return {**data, "status": "cancelled"}
        return data

    @model_validator(mode="after")
    def validate_event_time(self) -> Self:
        if self.all_day:
            if self.start_date is None or self.starts_at is not None or self.ends_at is not None:
                raise ValueError("all-day events need start_date and cannot have timestamps")
            if self.end_date is not None and self.end_date <= self.start_date:
                raise ValueError("end_date is exclusive and must be after start_date")
            return self

        if self.start_date is not None or self.end_date is not None:
            raise ValueError("timed events cannot have all-day dates")
        if self.ends_at is not None and (self.starts_at is None or self.ends_at <= self.starts_at):
            raise ValueError("ends_at requires starts_at and must be later")
        return self

    @property
    def has_room(self) -> bool:
        return bool(self.venue and _ROOM.search(self.venue))

    def content_hash(self) -> str:
        content = orjson.dumps(self.model_dump(mode="json"), option=orjson.OPT_SORT_KEYS)
        return hashlib.sha256(content).hexdigest()

    def bounds(self) -> tuple[datetime, datetime] | None:
        if self.start_date is not None:
            zone = ZoneInfo(self.timezone)
            end = self.end_date or self.start_date + timedelta(days=1)
            return (
                datetime.combine(self.start_date, time.min, zone),
                datetime.combine(end, time.min, zone),
            )
        if self.starts_at is None:
            return None
        return self.starts_at, self.ends_at or self.starts_at
