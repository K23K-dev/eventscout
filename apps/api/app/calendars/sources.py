from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from functools import partial
from urllib.parse import urljoin

from app.calendars import carbonhouse, gatech, ical, nature, puppetry, tribe, trumba
from app.calendars.records import SourceCollection
from app.models import SourceInput

Collector = Callable[..., Awaitable[SourceCollection]]


@dataclass(frozen=True)
class CalendarSource:
    config: SourceInput
    collect: Collector


def _source(slug: str, publisher: str, url: str, collect: Collector) -> CalendarSource:
    config = SourceInput(slug=slug, publisher=publisher, url=url)
    return CalendarSource(config, collect)


def _localist(slug: str, publisher: str, url: str, feed: str = "calendar.ics") -> CalendarSource:
    collect = partial(ical.collect_localist, url=f"{url}/{feed}")
    return _source(slug, publisher, url, collect)


def _library(slug: str, publisher: str, library: str) -> CalendarSource:
    url = f"{ical.LIBRARY_URLS[library]}/events"
    return _source(slug, publisher, url, partial(ical.collect_communico, library=library))


def _carbonhouse(slug: str, publisher: str, url: str, venue: str) -> CalendarSource:
    collect = partial(carbonhouse.collect, calendar_url=url, default_venue=venue)
    return _source(slug, publisher, url, collect)


def _tribe(
    slug: str, publisher: str, url: str, collect: Collector = tribe.collect
) -> CalendarSource:
    endpoint = urljoin(url, "/wp-json/tribe/events/v1/events")
    return _source(slug, publisher, url, partial(collect, api_url=endpoint))


_ARTSATL_EXCLUDED_CITIES = frozenset(
    {
        "athens",
        "chattanooga",
        "columbus",
        "gainesville",
        "highlands",
        "lagrange",
        "macon",
        "rabun gap",
        "rome",
        "savannah",
        "summerville",
    }
)

SOURCES = (
    _source(
        "gt-calendar",
        "Georgia Tech",
        "https://calendar.gatech.edu/rss-feeds",
        gatech.collect,
    ),
    _source(
        "emory-calendar",
        "Emory University",
        "https://www.emory.edu/events",
        trumba.collect,
    ),
    _localist(
        "gsu-calendar",
        "Georgia State University",
        "https://calendar.gsu.edu",
        feed="calendar/1.ics",
    ),
    _localist(
        "ksu-calendar",
        "Kennesaw State University",
        "https://calendar.kennesaw.edu",
    ),
    _localist(
        "agnes-scott-calendar",
        "Agnes Scott College",
        "https://calendar.agnesscott.edu",
    ),
    _library(
        "dekalb-library",
        "DeKalb County Public Library",
        "dekalb",
    ),
    _library(
        "gwinnett-library",
        "Gwinnett County Public Library",
        "gwinnettpl",
    ),
    _source(
        "trees-atlanta",
        "Trees Atlanta",
        nature.TREES_URL,
        nature.collect_trees,
    ),
    _tribe(
        "piedmont-park",
        "Piedmont Park Conservancy",
        "https://piedmontpark.org/calendar/",
    ),
    _tribe(
        "travel-cobb",
        "Cobb Travel & Tourism",
        "https://travelcobb.org/cobb-county-events/",
        partial(tribe.collect, crawl_delay=20),
    ),
    _tribe(
        "artsatl",
        "ArtsATL",
        "https://www.artsatl.org/calendar/",
        partial(tribe.collect, excluded_cities=_ARTSATL_EXCLUDED_CITIES),
    ),
    _carbonhouse(
        "atlanta-symphony",
        "Atlanta Symphony Orchestra",
        "https://www.aso.org/events",
        "Atlanta Symphony Hall",
    ),
    _carbonhouse(
        "fox-theatre",
        "Fox Theatre",
        "https://www.foxtheatre.org/events",
        "Fox Theatre, 660 Peachtree Street NE, Atlanta, GA",
    ),
    _carbonhouse(
        "state-farm-arena",
        "State Farm Arena",
        "https://www.statefarmarena.com/events",
        "State Farm Arena, 1 State Farm Drive, Atlanta, GA",
    ),
    _source(
        "center-for-puppetry-arts",
        "Center for Puppetry Arts",
        puppetry.CALENDAR_URL,
        puppetry.collect,
    ),
)
