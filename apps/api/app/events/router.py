import asyncio
import logging
from collections.abc import AsyncGenerator
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from psycopg import Error as DatabaseError

from app.database import connect_database
from app.events.models import EventFilters, EventPage, EventResponse
from app.events.repository import EventRepository
from app.settings import Settings

logger = logging.getLogger(__name__)


def create_events_router(settings: Settings) -> APIRouter:
    router = APIRouter(prefix="/api/events")

    async def repository() -> AsyncGenerator[EventRepository]:
        if settings.missing("database_url"):
            raise HTTPException(status_code=503, detail="The event catalog is unavailable.")
        try:
            async with (
                asyncio.timeout(8),
                connect_database(settings) as connection,
                connection.transaction(),
            ):
                await connection.execute(
                    "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"
                )
                await connection.execute("SET LOCAL statement_timeout = '5s'")
                yield EventRepository(connection)
        except (DatabaseError, TimeoutError) as exc:
            logger.warning("Event catalog request failed: %s", type(exc).__name__)
            raise HTTPException(
                status_code=503, detail="The event catalog is temporarily unavailable."
            ) from None

    @router.get("")
    async def list_events(
        filters: Annotated[EventFilters, Query()],
        catalog: Annotated[EventRepository, Depends(repository)],
    ) -> EventPage:
        return await catalog.search(filters)

    @router.get("/{event_id}")
    async def get_event(
        event_id: UUID, catalog: Annotated[EventRepository, Depends(repository)]
    ) -> EventResponse:
        event = await catalog.get(event_id)
        if event is None:
            raise HTTPException(status_code=404, detail="Event not found.")
        return event

    return router
