from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime

import httpx
from pydantic import ValidationError

from app.models import EventContent

_RECORD_ERRORS = (httpx.HTTPError, TimeoutError, ValueError, TypeError, LookupError, AttributeError)


@dataclass(frozen=True)
class ParsedEvent:
    external_id: str
    content: EventContent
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
    if (bounds := content.bounds()) is None:
        return False
    begins, finishes = bounds
    return begins < end and (finishes > start if finishes > begins else begins >= start)
