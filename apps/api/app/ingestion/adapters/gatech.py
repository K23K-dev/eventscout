import asyncio
import re
from datetime import UTC, datetime
from html import unescape
from urllib.parse import urljoin, urlsplit
from xml.etree import ElementTree

import httpx
from bs4 import BeautifulSoup, Tag
from pydantic import HttpUrl

from app.ingestion.adapters.http import fetch_bytes
from app.ingestion.adapters.parsing import (
    PriceStatus,
    cost_price,
    described_price,
    location_kind,
    text,
)
from app.ingestion.records import ParsedEvent, ParseIssue, SourceCollection, issue_message
from app.models import EventContent

_REGISTRATION = re.compile(
    r"\b(?:register|registration|rsvp|tickets?|sign[ -]?up|join online)\b", re.I
)
_ACADEMIC_NOTICE = re.compile(
    r"\bdeadline\b|^(?:fall|spring|winter|summer|thanksgiving) break\b", re.I
)
_LABELS = (
    "Summary sentence",
    "Summary",
    "Event time",
    "Location",
    "Location URL",
    "Location email",
    "Location phone",
    "Fee",
    "Extras",
    "Associated importer",
    "Invited audience",
    "Mercury ID",
    "Source updated",
    "Groups",
)
_LABEL_PATTERN = re.compile(
    r"^[ \t]*(" + "|".join(re.escape(label) for label in _LABELS) + r")[ \t]*$",
    re.MULTILINE,
)

FEEDS = {
    "arts": 12,
    "career": 13,
    "conference": 14,
    "institute": 111,
    "other": 15,
    "seminar": 16,
    "special": 17,
    "sports": 18,
    "workshop": 20,
}


async def collect(
    client: httpx.AsyncClient, *, window_start: datetime, window_end: datetime
) -> SourceCollection:
    result = SourceCollection()
    semaphore = asyncio.Semaphore(2)

    async def feed(term: int) -> SourceCollection:
        async with semaphore:
            url = f"https://calendar.gatech.edu/taxonomy/term/{term}/feed"
            return parse_feed(await fetch_bytes(client, url))

    feeds = await asyncio.gather(*(feed(term) for term in FEEDS.values()), return_exceptions=True)
    for name, parsed in zip(FEEDS, feeds, strict=True):
        if isinstance(parsed, BaseException):
            result.issues.append(ParseIssue(None, f"{name}: {issue_message(parsed)}"))
            continue
        result.records_seen += parsed.records_seen
        result.issues.extend(parsed.issues)
        result.events.extend(
            event for event in parsed.events if not _ACADEMIC_NOTICE.search(event.content.title)
        )
    return result


def _decode(value: str) -> str:
    return unescape(unescape(value))


def _text(html: str) -> str:
    return " ".join(_decode(text(html)).split())


def _sections(html: str) -> tuple[str, dict[str, str]]:
    matches = list(_LABEL_PATTERN.finditer(html))
    sections = {}
    for index, match in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else len(html)
        sections[match.group(1)] = html[match.end() : end].strip()
    return html[: matches[0].start()] if matches else html, sections


def _aware_time(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("Event timestamps must include a timezone offset")
    return parsed.astimezone(UTC)


def _time_values(html: str) -> list[str]:
    return [
        value
        for tag in BeautifulSoup(html, "html.parser").find_all("time")
        if isinstance(value := tag.get("datetime"), str)
    ]


def _event_time(html: str) -> tuple[datetime, datetime | None]:
    values = _time_values(html)
    if len(values) not in (1, 2):
        raise ValueError("Expected one or two timestamps in Event time")
    times = [_aware_time(value) for value in values]
    return times[0], times[1] if len(times) == 2 else None


def _safe_url(value: str, *, base: str = "") -> HttpUrl:
    decoded = _decode(value).strip()
    return HttpUrl(urljoin(base, decoded) if base else decoded)


def _description(prefix: str, sections: dict[str, str]) -> str:
    soup = BeautifulSoup(prefix, "html.parser")
    removed = 0
    for node in list(soup.children):
        if isinstance(node, Tag) and node.name == "span" and removed < 3:
            node.decompose()
            removed += 1
        elif str(node).strip():
            break
    body = _text(str(soup))
    return body or _text(sections.get("Summary", sections.get("Summary sentence", "")))


def _leading_text(html: str) -> str:
    return _text(html.split("<", maxsplit=1)[0])


def _labels(soup: BeautifulSoup, path: str) -> list[str]:
    return sorted(
        {
            _text(str(tag))
            for tag in soup.find_all("a")
            if isinstance(href := tag.get("href"), str)
            and urlsplit(href).hostname == "calendar.gatech.edu"
            and urlsplit(href).path.startswith(path)
            and _text(str(tag))
        }
    )


def _registration_url(soup: BeautifulSoup, source_url: str) -> HttpUrl | None:
    for anchor in soup.find_all("a"):
        href = anchor.get("href")
        if isinstance(href, str) and _REGISTRATION.search(_text(str(anchor))):
            try:
                return _safe_url(href, base=source_url)
            except ValueError:
                continue
    return None


def _price(fee: str, tags: list[str], description: str) -> tuple[PriceStatus, str | None]:
    status, details = cost_price(fee)
    if status != "unknown" or details:
        return status, details
    if "free" in {tag.casefold() for tag in tags}:
        return "free", "Listed as Free by Georgia Tech"
    return described_price(description)


def _parse_item(item: ElementTree.Element, external_id: str) -> ParsedEvent:
    title = _text(item.findtext("title", ""))
    source_url = _safe_url(item.findtext("link", ""))
    html = item.findtext("description", "")
    prefix, sections = _sections(html)
    starts_at, ends_at = _event_time(sections.get("Event time", ""))
    description = _description(prefix, sections)
    soup = BeautifulSoup(html, "html.parser")
    tags = _labels(soup, "/event/listings/")
    audience = _labels(soup, "/event/invited-audience/")
    venue = _leading_text(sections.get("Location", "")) or None
    price_status, price_details = _price(_leading_text(sections.get("Fee", "")), tags, description)
    updated_values = _time_values(sections.get("Source updated", ""))
    source_updated_at = _aware_time(updated_values[0]) if updated_values else None
    content = EventContent(
        title=title,
        description=description,
        starts_at=starts_at,
        ends_at=ends_at,
        venue=venue,
        location_kind=location_kind(venue),
        region="gt",
        price_status=price_status,
        price_details=price_details,
        audience=audience,
        tags=tags,
        source_url=source_url,
        registration_url=_registration_url(soup, str(source_url)),
    )
    return ParsedEvent(external_id, content, source_updated_at)


def parse_feed(xml: bytes) -> SourceCollection:
    try:
        root = ElementTree.fromstring(xml)
    except ElementTree.ParseError as exc:
        raise ValueError("Georgia Tech returned invalid RSS XML") from exc
    if root.tag != "rss" or root.find("channel") is None:
        raise ValueError("Expected a Georgia Tech RSS channel")
    items = root.findall("./channel/item")
    result = SourceCollection(records_seen=len(items))
    for item in items:
        external_id = (item.findtext("guid") or "").strip()
        with result.issue_if_fails(external_id or None):
            result.events.append(_parse_item(item, external_id))
    return result
