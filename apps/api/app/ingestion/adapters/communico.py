import asyncio
import base64
import json
from datetime import datetime

import httpx

from app.ingestion.adapters.parsing import calendar_events, fetch_bytes, parse_calendar_events
from app.ingestion.records import SourceCollection

CALENDARS = {
    "dekalb": "https://events.dekalblibrary.org",
    "gwinnettpl": "https://gwinnettpl.libnet.info",
}


def _feed_params(location_id: str) -> dict[str, str]:
    filters = {
        "feedType": "ical",
        "filters": {
            "location": [location_id],
            "ages": ["all"],
            "types": ["all"],
            "tags": [],
            "term": "",
            "days": 1,
        },
    }
    return {"data": base64.b64encode(json.dumps(filters, separators=(",", ":")).encode()).decode()}


async def collect(
    client: httpx.AsyncClient,
    *,
    window_start: datetime,
    window_end: datetime,
    library: str,
) -> SourceCollection:
    base = CALENDARS[library]
    data = await fetch_bytes(client, f"https://api.communico.co/v1/{library}/locations")
    branches = {str(location["id"]): str(location["name"]) for location in json.loads(data)}
    result = SourceCollection()
    for location_id, name in {"all": "All locations", **branches}.items():
        await asyncio.sleep(1)
        with result.issue_if_fails(name):
            data = await fetch_bytes(client, f"{base}/feeds", params=_feed_params(location_id))
            components = [
                part
                for part in calendar_events(data)
                if str(part.get("UID", "")) or str(part.get("SUMMARY", ""))
            ]
            parsed = parse_calendar_events(components, communico_base=base)
            result.records_seen += parsed.records_seen
            result.issues.extend(issue for issue in parsed.issues if issue not in result.issues)
            result.events.extend(parsed.events)
    return result
