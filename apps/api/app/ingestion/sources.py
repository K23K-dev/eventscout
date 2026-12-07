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


SOURCES = {
    source.config.slug: source
    for source in (
        _source(
            "gt-calendar", "Georgia Tech", "https://calendar.gatech.edu/rss-feeds", gatech.collect
        ),
        _source(
            "emory-calendar", "Emory University", "https://www.emory.edu/events", trumba.collect
        ),
        _source(
            "gsu-calendar", "Georgia State University", "https://calendar.gsu.edu", localist.collect
        ),
        _source(
            "ksu-calendar",
            "Kennesaw State University",
            "https://calendar.kennesaw.edu",
            partial(localist.collect, url="https://calendar.kennesaw.edu/calendar.ics"),
        ),
        _source(
            "agnes-scott-calendar",
            "Agnes Scott College",
            "https://calendar.agnesscott.edu",
            partial(localist.collect, url="https://calendar.agnesscott.edu/calendar.ics"),
        ),
        _source(
            "dekalb-library",
            "DeKalb County Public Library",
            "https://events.dekalblibrary.org/events",
            partial(communico.collect, library="dekalb"),
        ),
        _source(
            "gwinnett-library",
            "Gwinnett County Public Library",
            "https://gwinnettpl.libnet.info/events",
            partial(communico.collect, library="gwinnettpl"),
        ),
        _source("trees-atlanta", "Trees Atlanta", nature.TREES_URL, nature.collect_trees),
        _source(
            "piedmont-park",
            "Piedmont Park Conservancy",
            "https://piedmontpark.org/calendar/",
            partial(
                tribe.collect, api_url="https://piedmontpark.org/wp-json/tribe/events/v1/events"
            ),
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
        _source(
            "atlanta-symphony",
            "Atlanta Symphony Orchestra",
            "https://www.aso.org/events",
            partial(
                carbonhouse.collect,
                calendar_url="https://www.aso.org/events",
                default_venue="Atlanta Symphony Hall",
            ),
        ),
        _source(
            "fox-theatre",
            "Fox Theatre",
            "https://www.foxtheatre.org/events",
            partial(
                carbonhouse.collect,
                calendar_url="https://www.foxtheatre.org/events",
                default_venue="Fox Theatre, 660 Peachtree Street NE, Atlanta, GA",
            ),
        ),
        _source(
            "state-farm-arena",
            "State Farm Arena",
            "https://www.statefarmarena.com/events",
            partial(
                carbonhouse.collect,
                calendar_url="https://www.statefarmarena.com/events",
                default_venue="State Farm Arena, 1 State Farm Drive, Atlanta, GA",
            ),
        ),
        _source(
            "center-for-puppetry-arts",
            "Center for Puppetry Arts",
            puppetry.CALENDAR_URL,
            puppetry.collect,
        ),
    )
}
