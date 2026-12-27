import hashlib
import json
from datetime import UTC, date, datetime, time, timedelta
from typing import Annotated, Any, Literal, Self
from zoneinfo import ZoneInfo

from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    HttpUrl,
    field_validator,
    model_validator,
)

ATLANTA = ZoneInfo("America/New_York")
UtcDatetime = Annotated[AwareDatetime, AfterValidator(lambda value: value.astimezone(UTC))]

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
    venue: str | None = None
    location_kind: Literal["in_person", "online", "hybrid", "unknown"] = "unknown"
    region: Literal["gt", "atlanta"] = "atlanta"
    price_status: Literal["free", "paid", "conditional", "unknown"] = "unknown"
    price_details: str | None = None
    audience: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    source_url: HttpUrl
    registration_url: HttpUrl | None = None
    status: Literal["scheduled", "cancelled"] = "scheduled"

    @model_validator(mode="before")
    @classmethod
    def cancelled_title(cls, data: Any) -> Any:
        title = str(data.get("title", "")) if isinstance(data, dict) else ""
        if title.lstrip(" *[(").casefold().startswith(("cancelled", "canceled")):
            return {**data, "status": "cancelled"}
        return data

    @field_validator("audience", "tags")
    @classmethod
    def normalize_labels(cls, value: list[str]) -> list[str]:
        return sorted({label.strip() for label in value if label.strip()})

    @field_validator("venue", "price_details")
    @classmethod
    def normalize_optional_text(cls, value: str | None) -> str | None:
        return value or None

    @model_validator(mode="after")
    def validate_event_time(self) -> Self:
        if self.all_day:
            if self.start_date is None or self.starts_at is not None or self.ends_at is not None:
                raise ValueError("all-day events need start_date and cannot have timestamps")
            if self.end_date is not None and self.end_date <= self.start_date:
                raise ValueError("end_date is exclusive and must be after start_date")
        else:
            if self.start_date is not None or self.end_date is not None:
                raise ValueError("timed events cannot have all-day dates")
            if self.ends_at is not None and (
                self.starts_at is None or self.ends_at <= self.starts_at
            ):
                raise ValueError("ends_at requires starts_at and must be later")
        return self

    def content_hash(self) -> str:
        content = json.dumps(
            self.model_dump(mode="json"),
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        )
        return hashlib.sha256(content.encode("utf-8")).hexdigest()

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
