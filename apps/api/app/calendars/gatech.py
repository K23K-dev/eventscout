# Collect and parse events from Georgia Tech's calendar RSS feeds

import re
from contextlib import suppress
from datetime import datetime
from html import unescape
from io import StringIO
from urllib.parse import urljoin, urlsplit
from xml.etree import ElementTree

import httpx
from bs4 import BeautifulSoup, Tag
from pydantic import HttpUrl

from app.calendars.parsing import cost_price, fetch_pages, location_kind, text
from app.calendars.records import ParsedEvent, SourceCollection, issue_message
from app.models import EventContent

# Event category IDs from Georgia Tech's RSS directory
# Use 16 for seminars despite the incorrect directory link and skip the unavailable student feed (19)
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

SECTION_LABELS = {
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
}


async def collect(client: httpx.AsyncClient, *, window_start: datetime, window_end: datetime) -> SourceCollection:
    academic_notice = re.compile(
        r"\bdeadline\b|^(?:fall|spring|winter|summer|thanksgiving) break\b",
        re.IGNORECASE,
    )

    result = SourceCollection()
    urls = [f"https://calendar.gatech.edu/taxonomy/term/{term}/feed" for term in FEEDS.values()]
    feeds = await fetch_pages(client, urls, parse=parse_feed, delay=0)

    for term, parsed in zip(FEEDS.values(), feeds, strict=True):
        if isinstance(parsed, BaseException):
            result.issues.append(f"Feed {term}: {issue_message(parsed)}")
            continue

        result.records_seen += parsed.records_seen
        result.issues.extend(parsed.issues)
        result.events.extend(event for event in parsed.events if not academic_notice.search(event.content.title))

    return result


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
            result.events.append(parse_item(item, external_id))

    return result


def parse_item(item: ElementTree.Element, external_id: str) -> ParsedEvent:
    title = text(item.findtext("title", ""))
    source_url = safe_url(item.findtext("link", ""))
    html = item.findtext("description", "")
    prefix, sections = split_sections(html)

    starts_at, ends_at = event_time(sections.get("Event time", ""))
    description = extract_description(prefix, sections)
    tags, audience, registration = links(html, source_url)
    venue = leading_text(sections.get("Location", "")) or None

    free = any(tag.casefold() == "free" for tag in tags)
    price_status, price_details = cost_price(
        leading_text(sections.get("Fee", "")),
        description,
        free_label="Listed as Free by Georgia Tech" if free else None,
    )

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
        registration_url=registration,
    )

    return ParsedEvent(external_id, content)


def split_sections(html: str) -> tuple[str, dict[str, str]]:
    intro: list[str] = []
    sections: dict[str, list[str]] = {}
    current = intro

    for line in StringIO(html):
        label = line.strip(" \t\n")
        if label in SECTION_LABELS:
            current = []
            sections[label] = current
        else:
            current.append(line)

    fields = {name: "".join(lines).strip() for name, lines in sections.items()}
    return "".join(intro), fields


def event_time(html: str) -> tuple[datetime, datetime | None]:
    soup = BeautifulSoup(html, "html.parser")
    times = []

    for tag in soup.find_all("time"):
        value = tag.get("datetime")
        if isinstance(value, str):
            times.append(datetime.fromisoformat(value))

    match times:
        case [start]:
            return start, None
        case [start, end]:
            return start, end
        case _:
            raise ValueError("Expected one or two timestamps in Event time")


def extract_description(prefix: str, sections: dict[str, str]) -> str:
    soup = BeautifulSoup(prefix, "html.parser")
    removed = 0

    for node in list(soup.children):
        if isinstance(node, Tag) and node.name == "span" and removed < 3:
            node.decompose()
            removed += 1
        elif str(node).strip():
            break

    body = text(str(soup))
    return body or text(sections.get("Summary", sections.get("Summary sentence", "")))


def links(html: str, source_url: HttpUrl) -> tuple[list[str], list[str], HttpUrl | None]:
    registration_pattern = re.compile(
        r"\b(?:register|registration|rsvp|tickets?|sign[ -]?up|join online)\b",
        re.IGNORECASE,
    )

    tags: list[str] = []
    audience: list[str] = []
    registration = None

    for anchor in BeautifulSoup(html, "html.parser").find_all("a", href=True):
        href = str(anchor["href"])
        label = text(anchor)
        url = urlsplit(href)

        if url.hostname == "calendar.gatech.edu":
            if url.path.startswith("/event/listings/"):
                tags.append(label)
            elif url.path.startswith("/event/invited-audience/"):
                audience.append(label)

        if registration is None and registration_pattern.search(label):
            with suppress(ValueError):
                registration = safe_url(href, base=str(source_url))

    return tags, audience, registration


def safe_url(value: str, *, base: str = "") -> HttpUrl:
    decoded = unescape(unescape(value))
    return HttpUrl(urljoin(base, decoded.strip()))


def leading_text(html: str) -> str:
    return text(html.split("<", maxsplit=1)[0])
