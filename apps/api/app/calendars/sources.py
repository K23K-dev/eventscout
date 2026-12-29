# Register the calendars EventScout collects events from and their collection methods

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from functools import partial
from urllib.parse import urljoin

from app.calendars import carbonhouse, gatech, ical, nature, puppetry, tribe, trumba
from app.calendars.records import SourceCollection
from app.models import SourceInput

# Exclude ArtsATL events outside the Atlanta area
ARTSATL_EXCLUDED_CITIES = {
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

Collector = Callable[..., Awaitable[SourceCollection]]


# Pair each calendar with its event collector
@dataclass(frozen=True)
class CalendarSource:
    config: SourceInput
    collect: Collector


# Create a CalendarSource from the calendar details and collector
def source(slug: str, publisher: str, url: str, collect: Collector) -> CalendarSource:
    config = SourceInput(slug=slug, publisher=publisher, url=url)
    return CalendarSource(config, collect)


# Configure a Localist calendar using its iCalendar feed
def localist_source(slug: str, publisher: str, url: str, feed: str = "calendar.ics") -> CalendarSource:
    collect = partial(ical.collect_localist, url=f"{url}/{feed}")  # Pre-fill the feed URL
    return source(slug, publisher, url, collect)


# Configure a library calendar using Communico
def library_source(slug: str, publisher: str, library: str) -> CalendarSource:
    url = f"{ical.LIBRARY_URLS[library]}/events"
    return source(slug, publisher, url, partial(ical.collect_communico, library=library))


# Configure a Tribe calendar using its WordPress REST API
def tribe_source(slug: str, publisher: str, url: str, collect: Collector = tribe.collect) -> CalendarSource:
    endpoint = urljoin(url, "/wp-json/tribe/events/v1/events")
    return source(slug, publisher, url, partial(collect, api_url=endpoint))


# Configure a Carbonhouse calendar with a fallback venue
def carbonhouse_source(slug: str, publisher: str, url: str, venue: str) -> CalendarSource:
    collect = partial(carbonhouse.collect, calendar_url=url, default_venue=venue)
    return source(slug, publisher, url, collect)


# Earlier sources take priority when multiple calendars list the same event
SOURCES = (
    source(
        "gt-calendar",
        "Georgia Tech",
        "https://calendar.gatech.edu/rss-feeds",
        gatech.collect,
    ),
    source(
        "emory-calendar",
        "Emory University",
        "https://www.emory.edu/events",
        trumba.collect,
    ),
    localist_source(
        "gsu-calendar",
        "Georgia State University",
        "https://calendar.gsu.edu",
        feed="calendar/1.ics",
    ),
    localist_source(
        "ksu-calendar",
        "Kennesaw State University",
        "https://calendar.kennesaw.edu",
    ),
    localist_source(
        "agnes-scott-calendar",
        "Agnes Scott College",
        "https://calendar.agnesscott.edu",
    ),
    library_source(
        "dekalb-library",
        "DeKalb County Public Library",
        "dekalb",
    ),
    library_source(
        "gwinnett-library",
        "Gwinnett County Public Library",
        "gwinnettpl",
    ),
    source(
        "trees-atlanta",
        "Trees Atlanta",
        nature.TREES_URL,
        nature.collect_trees,
    ),
    tribe_source(
        "piedmont-park",
        "Piedmont Park Conservancy",
        "https://piedmontpark.org/calendar/",
    ),
    tribe_source(
        "travel-cobb",
        "Cobb Travel & Tourism",
        "https://travelcobb.org/cobb-county-events/",
        partial(tribe.collect, crawl_delay=20),
    ),
    tribe_source(
        "artsatl",
        "ArtsATL",
        "https://www.artsatl.org/calendar/",
        partial(tribe.collect, excluded_cities=ARTSATL_EXCLUDED_CITIES),
    ),
    carbonhouse_source(
        "atlanta-symphony",
        "Atlanta Symphony Orchestra",
        "https://www.aso.org/events",
        "Atlanta Symphony Hall",
    ),
    carbonhouse_source(
        "fox-theatre",
        "Fox Theatre",
        "https://www.foxtheatre.org/events",
        "Fox Theatre, 660 Peachtree Street NE, Atlanta, GA",
    ),
    carbonhouse_source(
        "state-farm-arena",
        "State Farm Arena",
        "https://www.statefarmarena.com/events",
        "State Farm Arena, 1 State Farm Drive, Atlanta, GA",
    ),
    source(
        "center-for-puppetry-arts",
        "Center for Puppetry Arts",
        puppetry.CALENDAR_URL,
        puppetry.collect,
    ),
)
