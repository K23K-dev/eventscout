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


@dataclass
class SourceCollection:
    events: list[ParsedEvent] = field(default_factory=list)
    records_seen: int = 0
    issues: list[str] = field(default_factory=list)

    @contextmanager
    def issue_if_fails(self, external_id: str | None) -> Iterator[None]:
        try:
            yield
        except _RECORD_ERRORS as exc:
            prefix = f"{external_id}: " if external_id else ""
            self.issues.append(prefix + issue_message(exc))


def issue_message(exc: BaseException) -> str:
    if isinstance(exc, httpx.HTTPStatusError):
        return f"HTTP {exc.response.status_code}"
    if isinstance(exc, ValidationError):
        fields = []
        for error in exc.errors(include_input=False, include_url=False, include_context=False):
            if error["loc"]:
                fields.append(".".join(map(str, error["loc"])))
            elif error["type"].startswith("url_"):
                fields.append("URL")
            else:
                return f"Invalid {exc.title}: {error['msg'].removeprefix('Value error, ')}"
        return f"Invalid event fields: {', '.join(fields)}"
    return str(exc) if isinstance(exc, ValueError) else type(exc).__name__


def in_window(content: EventContent, start: datetime, end: datetime) -> bool:
    if (bounds := content.bounds()) is None:
        return False
    begins, finishes = bounds
    if finishes > begins:
        return begins < end and finishes > start
    return start <= begins < end
