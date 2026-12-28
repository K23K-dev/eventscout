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

FEEDS = (12, 13, 14, 111, 15, 16, 17, 18, 20)

ACADEMIC_NOTICE = re.compile(
    r"\bdeadline\b|^(?:fall|spring|winter|summer|thanksgiving) break\b",
    re.IGNORECASE,
)


async def collect(
    client: httpx.AsyncClient, *, window_start: datetime, window_end: datetime
) -> SourceCollection:
    result = SourceCollection()
    urls = [f"https://calendar.gatech.edu/taxonomy/term/{term}/feed" for term in FEEDS]
    feeds = await fetch_pages(client, urls, parse=parse_feed, delay=0)
    for term, parsed in zip(FEEDS, feeds, strict=True):
        if isinstance(parsed, BaseException):
            result.issues.append(f"Feed {term}: {issue_message(parsed)}")
            continue
        result.records_seen += parsed.records_seen
        result.issues.extend(parsed.issues)
        result.events.extend(
            event for event in parsed.events if not ACADEMIC_NOTICE.search(event.content.title)
        )
    return result


def decode(value: str) -> str:
    return unescape(unescape(value))


def clean_text(html: str | Tag) -> str:
    return " ".join(decode(text(html)).split())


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


def safe_url(value: str, *, base: str = "") -> HttpUrl:
    return HttpUrl(urljoin(base, decode(value).strip()))


def extract_description(prefix: str, sections: dict[str, str]) -> str:
    soup = BeautifulSoup(prefix, "html.parser")
    removed = 0
    for node in list(soup.children):
        if isinstance(node, Tag) and node.name == "span" and removed < 3:
            node.decompose()
            removed += 1
        elif str(node).strip():
            break
    body = clean_text(str(soup))
    return body or clean_text(sections.get("Summary", sections.get("Summary sentence", "")))


def leading_text(html: str) -> str:
    return clean_text(html.split("<", maxsplit=1)[0])


REGISTRATION = re.compile(
    r"\b(?:register|registration|rsvp|tickets?|sign[ -]?up|join online)\b",
    re.IGNORECASE,
)


def links(html: str, source_url: HttpUrl) -> tuple[list[str], list[str], HttpUrl | None]:
    tags: list[str] = []
    audience: list[str] = []
    registration = None
    for anchor in BeautifulSoup(html, "html.parser").find_all("a", href=True):
        href = str(anchor["href"])
        label = clean_text(anchor)
        url = urlsplit(href)
        if url.hostname == "calendar.gatech.edu":
            if url.path.startswith("/event/listings/"):
                tags.append(label)
            elif url.path.startswith("/event/invited-audience/"):
                audience.append(label)
        if registration is None and REGISTRATION.search(label):
            with suppress(ValueError):
                registration = safe_url(href, base=str(source_url))
    return tags, audience, registration


def parse_item(item: ElementTree.Element, external_id: str) -> ParsedEvent:
    title = clean_text(item.findtext("title", ""))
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
