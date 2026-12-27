from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from functools import partial

from app.ingestion.adapters import (
    carbonhouse,
    communico,
    gatech,
    localist,
    nature,
    puppetry,
    tribe,
    trumba,
)
from app.ingestion.records import SourceCollection
from app.models import SourceInput

Collector = Callable[..., Awaitable[SourceCollection]]


@dataclass(frozen=True)
class CalendarSource:
    config: SourceInput
    collect: Collector


def _source(slug: str, publisher: str, url: str, collect: Collector) -> CalendarSource:
    return CalendarSource(SourceInput(slug=slug, publisher=publisher, url=url), collect)


def _localist(slug: str, publisher: str, url: str) -> CalendarSource:
    return _source(slug, publisher, url, partial(localist.collect, url=f"{url}/calendar.ics"))


def _library(slug: str, publisher: str, library: str) -> CalendarSource:
    url = f"{communico.CALENDARS[library]}/events"
    return _source(slug, publisher, url, partial(communico.collect, library=library))


def _carbonhouse(slug: str, publisher: str, url: str, venue: str) -> CalendarSource:
    collect = partial(carbonhouse.collect, calendar_url=url, default_venue=venue)
    return _source(slug, publisher, url, collect)


SOURCES = (
    _source("gt-calendar", "Georgia Tech", "https://calendar.gatech.edu/rss-feeds", gatech.collect),
    _source("emory-calendar", "Emory University", "https://www.emory.edu/events", trumba.collect),
    _source(
        "gsu-calendar", "Georgia State University", "https://calendar.gsu.edu", localist.collect
    ),
    _localist("ksu-calendar", "Kennesaw State University", "https://calendar.kennesaw.edu"),
    _localist("agnes-scott-calendar", "Agnes Scott College", "https://calendar.agnesscott.edu"),
    _library("dekalb-library", "DeKalb County Public Library", "dekalb"),
    _library("gwinnett-library", "Gwinnett County Public Library", "gwinnettpl"),
    _source("trees-atlanta", "Trees Atlanta", nature.TREES_URL, nature.collect_trees),
    _source(
        "piedmont-park",
        "Piedmont Park Conservancy",
        "https://piedmontpark.org/calendar/",
        partial(tribe.collect, api_url="https://piedmontpark.org/wp-json/tribe/events/v1/events"),
    ),
    _source(
        "travel-cobb",
        "Cobb Travel & Tourism",
        "https://travelcobb.org/cobb-county-events/",
        partial(
            tribe.collect,
            api_url="https://travelcobb.org/wp-json/tribe/events/v1/events",
            crawl_delay=20,
        ),
    ),
    _source(
        "artsatl",
        "ArtsATL",
        "https://www.artsatl.org/calendar/",
        partial(
            tribe.collect,
            api_url="https://www.artsatl.org/wp-json/tribe/events/v1/events",
            excluded_cities=frozenset(
                "athens,gainesville,columbus,lagrange,savannah,macon,rome,chattanooga,"
                "summerville,highlands,rabun gap".split(",")
            ),
        ),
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
