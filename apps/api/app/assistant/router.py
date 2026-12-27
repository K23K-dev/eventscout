import asyncio
import logging
from collections.abc import AsyncIterable, AsyncIterator, Awaitable, Callable
from datetime import datetime
from typing import Annotated

import jwt
from fastapi import APIRouter, Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.sse import EventSourceResponse, ServerSentEvent
from openai import AsyncOpenAI
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.assistant.graph import MAX_CARDS, Turn, build_graph
from app.assistant.intent import ChatContext, SearchState
from app.models import ATLANTA
from app.settings import Settings

logger = logging.getLogger(__name__)

_FAILED = "Something went wrong answering that. Please try again."
BearerToken = Annotated[HTTPAuthorizationCredentials | None, Depends(HTTPBearer(auto_error=False))]


class TurnRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    message: str = Field(min_length=1, max_length=500)
    search: SearchState | None = None

    @field_validator("search")
    @classmethod
    def small_search(cls, value: SearchState | None) -> SearchState | None:
        if value is not None and len(value.model_dump_json()) > 2000:
            raise ValueError("The search is too large")
        return value


def _sign_in_dependency(supabase_url: str | None) -> Callable[[BearerToken], Awaitable[None]]:
    issuer = f"{(supabase_url or '').rstrip('/')}/auth/v1"
    keys = None
    if supabase_url:
        keys = jwt.PyJWKClient(
            f"{issuer}/.well-known/jwks.json", lifespan=600, timeout=5, cooldown_duration=60
        )

    async def signed_in(credentials: BearerToken) -> None:
        if credentials is None:
            raise HTTPException(status_code=401, detail="Sign in to use AI search.")
        if keys is None:
            raise HTTPException(status_code=503, detail="Sign-in isn't configured.")
        try:
            key = await asyncio.to_thread(keys.get_signing_key_from_jwt, credentials.credentials)
            jwt.decode(
                credentials.credentials,
                key,
                algorithms=["ES256"],
                audience="authenticated",
                issuer=issuer,
                leeway=30,
                options={"require": ["exp", "iat", "sub"]},
            )
        except (jwt.PyJWTError, ValueError):
            raise HTTPException(status_code=401, detail="Sign in again to use AI search.") from None

    return signed_in


def create_assistant_router(settings: Settings) -> APIRouter:
    router = APIRouter(prefix="/api")
    signed_in = _sign_in_dependency(settings.supabase_url)
    turn_slots = asyncio.Semaphore(2)
    graph = build_graph(settings)

    async def run_graph(previous: SearchState | None, context: ChatContext) -> AsyncIterator[Turn]:
        updates = graph.astream({"previous": previous}, context=context, stream_mode="updates")
        async for update in updates:
            for step in update.values():
                yield step

    @router.post("/turns", response_class=EventSourceResponse, dependencies=[Depends(signed_in)])
    async def ask(request: TurnRequest) -> AsyncIterable[ServerSentEvent]:
        yield ServerSentEvent(event="status", data={"stage": "understanding"})
        today = datetime.now(ATLANTA).date()
        answer = None

        try:
            api_key = settings.openai_api_key
            async with turn_slots, AsyncOpenAI(api_key=api_key.get_secret_value()) as openai:
                context = ChatContext(
                    openai=openai,
                    model=settings.openai_model,
                    message=request.message,
                    today=today,
                )

                async for step in run_graph(request.search, context):
                    if "answer" in step:
                        answer = step["answer"]
                    elif "search" in step:
                        yield ServerSentEvent(event="status", data={"stage": "searching"})
                    elif "evidence" in step:
                        candidates = step["evidence"][:MAX_CARDS]
                        yield ServerSentEvent(event="results", data={"events": candidates})
                        yield ServerSentEvent(event="status", data={"stage": "writing"})

                if answer is None:
                    raise RuntimeError("Chat workflow ended without an answer")
        except Exception:
            logger.exception("Chat turn failed")
            yield ServerSentEvent(event="error", data={"message": _FAILED})
            return

        yield ServerSentEvent(event="answer", data=answer)

    return router
