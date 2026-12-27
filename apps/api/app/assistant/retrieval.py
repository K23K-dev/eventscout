import asyncio
import logging
import re
from collections import defaultdict
from typing import Any
from uuid import UUID

from openai import AsyncOpenAI, OpenAIError
from pinecone import AsyncPinecone, DenseVectorQuery, PineconeError

from app.assistant.intent import SearchState
from app.catalog import (
    EXACT_FILTERS,
    MAX_QUERY_LENGTH,
    EventFilters,
    EventRepository,
    EventResponse,
)
from app.settings import EMBEDDING_MODEL, NAMESPACE, Settings

logger = logging.getLogger(__name__)
RANKING_LIMIT = 30
RANK_OFFSET = 60

_WEEKDAY = r"(?:mon|tues?|wed(?:nes)?|thu(?:rs?)?|fri|sat(?:ur)?|sun)(?:day)?"
_MONTH = (
    r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?"
    r"|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
)
_DAY = r"(?:0?[1-9]|[12]\d|3[01])"
_WRITTEN_DATE = rf"{_MONTH}\.?\s+{_DAY}(?:st|nd|rd|th)?" r"(?:,?\s+\d{4})?"
_ISO_DATE = r"\d{4}-(?:0[1-9]|1[0-2])-(?:0[1-9]|[12]\d|3[01])"
_US_DATE = rf"(?:0?[1-9]|1[0-2])/{_DAY}" r"(?:/(?:\d{2}|\d{4}))?"
_DATES = re.compile(
    rf"\b(?:{_WEEKDAY}[.,]?\s+)?(?:{_WRITTEN_DATE}|{_ISO_DATE}|{_US_DATE})\b",
    re.IGNORECASE,
)


def fuse(*rankings: list[UUID]) -> list[UUID]:
    scores: defaultdict[UUID, float] = defaultdict(float)
    for ranking in rankings:
        for rank, event_id in enumerate(ranking, start=1):
            scores[event_id] += 1 / (RANK_OFFSET + rank)

    return sorted(scores, key=lambda event_id: (-scores[event_id], str(event_id)))


def vector_filter(filters: EventFilters) -> dict[str, Any]:
    start, end = filters.window()
    exact = filters.model_dump(include=set(EXACT_FILTERS), exclude_none=True)
    return {
        "starts_at": {"$lt": int(end.timestamp())},
        "ends_at": {"$gte": int(start.timestamp())},
        **{name: {"$eq": value} for name, value in exact.items()},
    }


def distinct(events: list[EventResponse]) -> list[EventResponse]:
    seen: set[tuple[str, object]] = set()
    kept: list[EventResponse] = []

    for event in events:
        title = _words(_DATES.sub(" ", event.title)) or _words(event.title)
        start = event.start_date if event.all_day else event.starts_at
        venue = _words(event.venue or "")

        keys: set[tuple[str, object]] = set()
        if venue:
            keys.add((title, venue))
        if start and not event.has_room:
            keys.add((title, start))

        if keys.isdisjoint(seen):
            kept.append(event)
            seen.update(keys)
    return kept


def _words(value: str) -> str:
    return " ".join(re.findall(r"\w+", value.casefold()))


async def search_events(
    settings: Settings, openai: AsyncOpenAI, search: SearchState
) -> list[EventResponse]:
    filters = search.filters()
    query = search.query.strip()
    keywords = search.keyword_query().strip()
    keyword_filters = filters.model_copy(update={"q": keywords or None, "page_size": RANKING_LIMIT})

    async with settings.connect() as connection:
        repository = EventRepository(connection)
        if not query:
            return distinct(await repository.ranked_page(keyword_filters))

        async with asyncio.TaskGroup() as tasks:
            vector_task = tasks.create_task(
                _vector_ranking(openai, settings, search.query, filters)
            )
            keyword_ids = await repository.ranked_ids(keyword_filters) if keywords else []
        vector_ids = vector_task.result()

        if not keywords and not vector_ids:
            fallback = keyword_filters.model_copy(update={"q": query[:MAX_QUERY_LENGTH]})
            return distinct(await repository.ranked_page(fallback))

        ranked_ids = fuse(keyword_ids, vector_ids)
        events = await repository.get_many(ranked_ids, filters)

    by_id = {event.id: event for event in events}
    return distinct([by_id[event_id] for event_id in ranked_ids if event_id in by_id])


async def _vector_ranking(
    openai: AsyncOpenAI, settings: Settings, query: str, filters: EventFilters
) -> list[UUID]:
    try:
        response = await openai.embeddings.create(
            model=EMBEDDING_MODEL,
            input=[query],
            timeout=10,
        )

        async with (
            AsyncPinecone(api_key=settings.pinecone_api_key.get_secret_value()) as pinecone,
            await pinecone.index(settings.pinecone_index) as index,
        ):
            vector_query = DenseVectorQuery(field="embedding", values=response.data[0].embedding)
            matches = await index.documents.search(
                namespace=NAMESPACE,
                score_by=[vector_query],
                top_k=RANKING_LIMIT,
                filter=vector_filter(filters),
                timeout=5,
            )
    except (OpenAIError, PineconeError, TimeoutError) as exc:
        logger.warning("Vector search unavailable (%s); using keyword results", type(exc).__name__)
        return []

    ids = []
    for match in matches.matches:
        try:
            ids.append(UUID(match.id))
        except ValueError:
            logger.warning("Skipping vector match with an invalid event ID")
    return ids
