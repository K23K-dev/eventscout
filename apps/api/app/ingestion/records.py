from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

import httpx
from pydantic import ValidationError

from app.models import EventContent

_RECORD_ERRORS = (httpx.HTTPError, TimeoutError, ValueError, TypeError, LookupError, AttributeError)


@dataclass(frozen=True)
class ParsedEvent:
    external_id: str
    content: EventContent
    source_updated_at: datetime | None = None
    image_url: str | None = None
    source_url_is_collection: bool = False

    def __post_init__(self) -> None:
        if not self.external_id.strip():
            raise ValueError("Missing a stable event ID")


@dataclass(frozen=True)
class ParseIssue:
    external_id: str | None
    message: str


@dataclass
class SourceCollection:
    events: list[ParsedEvent] = field(default_factory=list)
    records_seen: int = 0
    issues: list[ParseIssue] = field(default_factory=list)

    @contextmanager
    def issue_if_fails(self, external_id: str | None) -> Iterator[None]:
        try:
            yield
        except _RECORD_ERRORS as exc:
            self.issues.append(ParseIssue(external_id, issue_message(exc)))


def issue_message(exc: BaseException) -> str:
    if isinstance(exc, httpx.HTTPStatusError):
        return f"HTTP {exc.response.status_code}"
    if isinstance(exc, ValidationError):
        fields = (".".join(map(str, error["loc"])) or "URL" for error in exc.errors())
        return f"Invalid event fields: {', '.join(fields)}"
    return str(exc) if isinstance(exc, ValueError) else type(exc).__name__


def in_window(content: EventContent, start: datetime, end: datetime) -> bool:
    if content.start_date is not None:
        timezone = ZoneInfo(content.timezone)
        begins = datetime.combine(content.start_date, time.min, timezone)
        finishes = datetime.combine(
            content.end_date or content.start_date + timedelta(days=1), time.min, timezone
        )
        return begins < end and finishes > start
    if content.starts_at is None:
        return False
    return content.starts_at < end and (
        content.ends_at > start if content.ends_at else content.starts_at >= start
    )
