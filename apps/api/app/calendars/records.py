# Define how calendar collectors return parsed events and report errors

from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime

import httpx
from pydantic import ValidationError

from app.models import EventContent


# Pair event details with metadata from the original calendar listing
@dataclass(frozen=True)
class ParsedEvent:
    external_id: str
    content: EventContent
    image_url: str | None = None
    source_url_is_collection: bool = False  # Ignore shared source URLs during deduplication

    # Reject blank IDs to prevent events from overwriting each other during import
    def __post_init__(self) -> None:
        if not self.external_id.strip():
            raise ValueError("Missing a stable event ID")


# Track collected events, total records encountered and collection errors
@dataclass
class SourceCollection:
    events: list[ParsedEvent] = field(default_factory=list)
    records_seen: int = 0
    issues: list[str] = field(default_factory=list)

    # Record collection errors without interrupting the remaining work
    @contextmanager
    def issue_if_fails(self, external_id: str | None) -> Generator[None]:
        try:
            yield  # Pause here while the code inside the with block runs
        except (httpx.HTTPError, TimeoutError, ValueError, TypeError, LookupError, AttributeError) as exc:
            prefix = f"{external_id}: " if external_id else ""
            self.issues.append(prefix + issue_message(exc))


# Convert collection exceptions into concise error messages
def issue_message(exc: BaseException) -> str:
    if isinstance(exc, httpx.HTTPStatusError):
        return f"HTTP {exc.response.status_code}"

    if isinstance(exc, ValidationError):
        error = exc.errors(include_input=False)[0]
        field = ".".join(map(str, error["loc"]))
        return f"{field}: {error['msg']}" if field else error["msg"]

    return str(exc) if isinstance(exc, ValueError) else type(exc).__name__


# Check whether an event overlaps the requested time window
def in_window(content: EventContent, start: datetime, end: datetime) -> bool:
    bounds = content.bounds()

    if bounds is None:
        return False

    begins, finishes = bounds
    if finishes > begins:
        return begins < end and finishes > start

    return start <= begins < end  # Check only the start time for point events
