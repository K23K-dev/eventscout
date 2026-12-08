import asyncio
import logging
from collections.abc import AsyncIterable
from datetime import datetime
from typing import Annotated, cast
from uuid import UUID

import jwt
from fastapi import APIRouter, Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.sse import EventSourceResponse, ServerSentEvent
from openai import AsyncOpenAI
from pinecone import AsyncPinecone
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.assistant.graph import MAX_CARDS, Turn, build_graph
from app.assistant.intent import SearchState
from app.events.models import EventResponse
from app.models import ATLANTA
from app.settings import Settings

logger = logging.getLogger(__name__)

_FAILED = "Something went wrong answering that. Please try again."


class TurnRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    message: str = Field(min_length=1, max_length=500)
    search: SearchState | None = Field(
        default=None, description="The search the last answer returned, to follow up on it."
    )

    @field_validator("search")
    @classmethod
    def small_search(cls, value: SearchState | None) -> SearchState | None:
        if value is not None and len(value.model_dump_json()) > 2000:
            raise ValueError("The search is too large")
        return value


class TurnAnswer(BaseModel):
    reply: str | None = Field(default=None, description="Cites cards inline as [n].")
    cards: list[EventResponse] = Field(default_factory=list)
    clarification: str | None = Field(default=None, description="A question instead of results.")
    note: str | None = Field(default=None, description="Why a written reply is missing.")
    search: SearchState | None = Field(default=None, description="Send back to follow up.")


def create_assistant_router(settings: Settings) -> APIRouter:
    router = APIRouter(prefix="/api")
    bearer = HTTPBearer(auto_error=False)
    issuer = f"{(settings.supabase_url or '').rstrip('/')}/auth/v1"
    keys = jwt.PyJWKClient(
        f"{issuer}/.well-known/jwks.json", lifespan=600, timeout=5, cooldown_duration=60
    )
    writing = asyncio.Semaphore(2)

    async def signed_in(
        credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
    ) -> None:
        challenge = {"WWW-Authenticate": "Bearer"}
        if credentials is None:
            raise HTTPException(
                status_code=401, detail="Sign in to use AI search.", headers=challenge
            )
        if not settings.supabase_url:
            raise HTTPException(status_code=503, detail="Sign-in isn't configured.")
        try:
            key = await asyncio.to_thread(keys.get_signing_key_from_jwt, credentials.credentials)
            claims = jwt.decode(
                credentials.credentials,
                key,
                algorithms=["ES256"],
                audience="authenticated",
                issuer=issuer,
                leeway=30,
                options={"require": ["exp", "iat", "sub"]},
            )
            UUID(claims["sub"])
        except (jwt.PyJWTError, ValueError):
            raise HTTPException(
                status_code=401, detail="Sign in again to use AI search.", headers=challenge
            ) from None
        if settings.missing("database_url", "openai_api_key", "pinecone_api_key"):
            raise HTTPException(status_code=503, detail="AI search isn't configured.")

    @router.post("/turns", response_class=EventSourceResponse, dependencies=[Depends(signed_in)])
    async def ask(request: TurnRequest) -> AsyncIterable[ServerSentEvent]:
        yield ServerSentEvent(event="status", data={"stage": "understanding"})
        assert settings.openai_api_key and settings.pinecone_api_key
        today = datetime.now(ATLANTA).date()
        turn: Turn = {"message": request.message, "today": today, "previous": request.search}
        try:
            async with (
                writing,
                settings.connect() as connection,
                AsyncOpenAI(api_key=settings.openai_api_key.get_secret_value()) as openai,
                AsyncPinecone(api_key=settings.pinecone_api_key.get_secret_value()) as pc,
                await pc.index(settings.pinecone_index) as index,
            ):
                graph = build_graph(connection, openai, index, settings.openai_model)
                async for update in graph.astream(turn, stream_mode="updates"):
                    for node, changes in update.items():
                        turn.update(cast(Turn, changes))
                        if node == "parse" and not turn.get("clarification"):
                            yield ServerSentEvent(event="status", data={"stage": "searching"})
                        elif node == "retrieve":
                            candidates = turn.get("evidence", [])[:MAX_CARDS]
                            yield ServerSentEvent(event="results", data={"events": candidates})
                            yield ServerSentEvent(event="status", data={"stage": "writing"})
        except Exception:
            logger.exception("Chat turn failed")
            yield ServerSentEvent(event="error", data={"message": _FAILED})
            return
        answer = TurnAnswer(
            reply=turn.get("reply"),
            cards=turn.get("cards", []),
            clarification=turn.get("clarification"),
            note=turn.get("note"),
            search=turn.get("search", request.search),
        )
        yield ServerSentEvent(event="answer", data=answer)
        yield ServerSentEvent(event="done", data={})

    return router
