import asyncio
import re
from collections.abc import Callable
from datetime import date, datetime
from html import unescape
from urllib.parse import urljoin

import httpx
from bs4 import BeautifulSoup, Tag
from dateutil import parser
from dateutil.rrule import MONTHLY, rrule

from app.models import ATLANTA, LocationKind, PriceStatus

MEMBERS_ONLY = re.compile(r"\bmembers?[- ]only\b", re.IGNORECASE)
_ONLINE_TERMS = ("online", "virtual", "zoom", "webinar")
_ONLINE_PREFIXES = (*_ONLINE_TERMS, "microsoft teams")


def text(value: object, selector: str | None = None) -> str:
    if selector is not None and isinstance(value, Tag):
        value = value.select_one(selector)
    if isinstance(value, str) and ("<" in value or "&" in value):
        value = BeautifulSoup(value, "html.parser")
    if isinstance(value, Tag):
        value = unescape(value.get_text(" ", strip=True))
    return " ".join(value.split()) if isinstance(value, str) else ""


def location_kind(venue: str | None) -> LocationKind:
    place = (venue or "").strip().casefold()
    if place in {"", "tba", "tbd", "related link"}:
        return "unknown"
    if "hybrid" in place:
        return "hybrid"
    if place.startswith(_ONLINE_PREFIXES):
        return "online"
    if any(word in place for word in _ONLINE_TERMS):
        return "unknown"
    return "in_person"


def image_url(value: object, base: str = "") -> str | None:
    if isinstance(value, dict):
        value = value.get("url")
    if not isinstance(value, str) or not value.strip():
        return None
    url = urljoin(base, value.strip())
    return url if url.startswith("https://") else None


def local_time(value: str) -> datetime:
    return parser.parse(value).replace(tzinfo=ATLANTA)


def months(start: datetime, end: datetime) -> list[date]:
    first = start.astimezone(ATLANTA).date().replace(day=1)
    last = end.astimezone(ATLANTA).date()
    return [day.date() for day in rrule(MONTHLY, dtstart=first, until=last)]


_AMOUNT = r"\d+(?:\.\d{1,2})?"
_DOLLAR_PRICE = re.compile(
    rf"\$\s*({_AMOUNT})(?:\s*(?:[-–—]|to)\s*\$?\s*({_AMOUNT}))?",
    re.IGNORECASE,
)
_NEGATED_FREE = re.compile(
    r"\b(?:not|no(?: longer)?|never|isn['’]t|aren['’]t)"
    r"\s+(?:a\s+)?(?:free|complimentary)\b",
    re.IGNORECASE,
)
_FREE_WORDING = re.compile(
    r"\b(?:free(?!\s+(?:cancellation|parking))|no (?:charge|cost|fee)|complimentary)\b",
    re.IGNORECASE,
)
_FREE_ADMISSION = re.compile(
    r"\b(?:free (?:admission|event)"
    r"|(?:admission|event|program|registration|tickets?|workshop) (?:is|are|will be) free)\b",
    re.IGNORECASE,
)
_FREE_RESTRICTION = re.compile(
    r"\s+(?:(?:for|to)\s+(?!(?:everyone|all|the public)\b)"
    r"|(?:only|with|except|if|until|before)\b)",
    re.IGNORECASE,
)
_PAID_ADMISSION = re.compile(
    r"\b(?:admission|tickets?|prices?)\s*(?:is|are|from|:)?\s*\$[1-9]",
    re.IGNORECASE,
)


def cost_price(
    cost: str | None, description: str = "", *, free_label: str | None = None
) -> tuple[PriceStatus, str | None]:
    cost = " ".join((cost or "").split())
    value = cost.casefold()
    normalized = value.strip(" .!")
    if normalized in {"", "n/a", "na", "unknown", "tbd", "tba"}:
        if free_label:
            return "free", free_label
        return described_price(description)

    amounts = []
    for price, range_end in _DOLLAR_PRICE.findall(value):
        amounts.append(float(price))
        if range_end:
            amounts.append(float(range_end))

    if not amounts and re.fullmatch(_AMOUNT, normalized):
        amounts = [float(normalized)]

    mentions_free = _FREE_WORDING.search(value) is not None and not _NEGATED_FREE.search(value)
    if any(amount > 0 for amount in amounts):
        has_free_option = mentions_free or 0 in amounts
        return ("conditional" if has_free_option else "paid"), cost

    if mentions_free or amounts:
        qualified = re.search(
            r"\b(?:for|with|members?|students?|donations?|suggested|varies|except)\b", value
        )
        return ("conditional" if qualified else "free"), cost

    if re.search(r"\b(?:varies|donations?|members?|included (?:in|with))\b", value):
        return "conditional", cost
    return "unknown", cost


def described_price(description: str) -> tuple[PriceStatus, str | None]:
    match = _FREE_ADMISSION.search(description)
    if not match or _NEGATED_FREE.search(description):
        return "unknown", None
    if _FREE_RESTRICTION.match(description, match.end()) or _PAID_ADMISSION.search(description):
        return "conditional", None
    return "free", match[0]


async def fetch_bytes(
    client: httpx.AsyncClient, url: str, *, params: dict[str, str] | None = None
) -> bytes:
    async def get() -> httpx.Response:
        async with asyncio.timeout(60):
            return await client.get(url, params=params)

    try:
        response = await get()
    except (httpx.ReadTimeout, TimeoutError):
        await asyncio.sleep(1)
        response = await get()
    response.raise_for_status()
    return response.content


async def fetch_pages[T](
    client: httpx.AsyncClient, urls: list[str], *, parse: Callable[[bytes], T], delay: float
) -> list[T | BaseException]:
    semaphore = asyncio.Semaphore(2)

    async def fetch(url: str) -> T:
        async with semaphore:
            if delay:
                await asyncio.sleep(delay)
            return parse(await fetch_bytes(client, url))

    return await asyncio.gather(*(fetch(url) for url in urls), return_exceptions=True)
