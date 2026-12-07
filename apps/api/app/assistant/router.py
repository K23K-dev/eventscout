import asyncio
import logging
from collections.abc import AsyncIterable
from datetime import datetime
from typing import Annotated, cast

from fastapi import APIRouter, Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.sse import EventSourceResponse, ServerSentEvent
from openai import AsyncOpenAI
from pinecone import AsyncPinecone

from app.assistant.auth import InvalidToken, TokenVerifier
from app.assistant.graph import MAX_CARDS, Turn, build_graph
from app.assistant.models import TurnAnswer, TurnRequest
from app.database import connect_database
from app.models import ATLANTA
from app.settings import Settings

logger = logging.getLogger(__name__)

_FAILED = "Something went wrong answering that. Please try again."


def create_assistant_router(settings: Settings) -> APIRouter:
    router = APIRouter(prefix="/api")
    bearer = HTTPBearer(auto_error=False)
    verifier = TokenVerifier(settings.supabase_url) if settings.supabase_url else None
    writing = asyncio.Semaphore(2)

    async def signed_in(
        credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
    ) -> None:
        challenge = {"WWW-Authenticate": "Bearer"}
        if credentials is None:
            raise HTTPException(
                status_code=401, detail="Sign in to use AI search.", headers=challenge
            )
        if verifier is None:
            raise HTTPException(status_code=503, detail="Sign-in isn't configured.")
        try:
            await verifier.user_id(credentials.credentials)
        except InvalidToken:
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
                connect_database(settings) as connection,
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
