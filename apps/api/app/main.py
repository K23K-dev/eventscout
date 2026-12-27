import asyncio
import logging
from collections.abc import AsyncIterator
from typing import Annotated
from uuid import UUID

from fastapi import Depends, FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from psycopg import Error as DatabaseError

from app.assistant.router import create_assistant_router
from app.catalog import EventFilters, EventPage, EventRepository, EventResponse
from app.settings import Settings

logger = logging.getLogger(__name__)
settings = Settings()
app = FastAPI(title="EventScout", version="0.1.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_methods=["GET", "POST"],
    allow_headers=["Authorization", "Content-Type"],
)


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


async def get_catalog() -> AsyncIterator[EventRepository]:
    try:
        async with (
            asyncio.timeout(8),
            settings.connect() as connection,
            connection.transaction(),
        ):
            await connection.execute("SET LOCAL statement_timeout = '5s'")
            yield EventRepository(connection)
    except (DatabaseError, TimeoutError) as exc:
        logger.warning("Event catalog request failed: %s", type(exc).__name__)
        raise HTTPException(
            status_code=503, detail="The event catalog is temporarily unavailable."
        ) from None


Catalog = Annotated[EventRepository, Depends(get_catalog)]


@app.get("/api/events")
async def list_events(filters: Annotated[EventFilters, Query()], catalog: Catalog) -> EventPage:
    return await catalog.search(filters)


@app.get("/api/events/{event_id}")
async def get_event(event_id: UUID, catalog: Catalog) -> EventResponse:
    event = await catalog.get(event_id)
    if event is None:
        raise HTTPException(status_code=404, detail="Event not found.")
    return event


app.include_router(create_assistant_router(settings))
