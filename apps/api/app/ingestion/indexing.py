import logging
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from openai import AsyncOpenAI, OpenAIError
from pinecone import AsyncIndex, AsyncPinecone, PineconeError
from psycopg import AsyncConnection

from app.ingestion.enrichment import PROMPT_VERSION, summarize
from app.models import EventContent
from app.settings import Settings

logger = logging.getLogger(__name__)

EMBEDDING_MODEL = "text-embedding-3-small"
NAMESPACE = "events"


@dataclass
class IndexReport:
    enriched: int = 0
    rejected: int = 0
    embedded: int = 0
    removed: int = 0
    errors: list[str] = field(default_factory=list)


def embedding_text(content: EventContent, summary: str | None, topics: Sequence[str]) -> str:
    lines = [
        content.title,
        f"Summary: {summary}" if summary else "",
        f"Kind: {', '.join(topics)}" if topics else "",
        f"Venue: {content.venue}" if content.venue else "",
        f"Topics: {', '.join(content.tags)}" if content.tags else "",
        f"Audience: {', '.join(content.audience)}" if content.audience else "",
        content.description[:6000],
    ]
    return "\n".join(line for line in lines if line)


async def run_indexing(settings: Settings) -> IndexReport:
    report = IndexReport()
    async with (
        settings.connect() as connection,
        AsyncOpenAI(api_key=settings.openai_api_key.get_secret_value()) as openai,
        AsyncPinecone(api_key=settings.pinecone_api_key.get_secret_value()) as pinecone,
        await pinecone.index(settings.pinecone_index) as index,
    ):
        while True:
            cursor = await connection.execute(
                """SELECT id, event_id, content_version, operation FROM eventscout.index_jobs
                   WHERE status <> 'succeeded' ORDER BY created_at LIMIT 50"""
            )
            if not (jobs := await cursor.fetchall()):
                break
            try:
                await _apply(connection, openai, settings.openai_model, index, jobs, report)
            except (OpenAIError, PineconeError, TimeoutError) as exc:
                report.errors.append(f"{type(exc).__name__}: {exc}"[:500])
                break
            logger.info("Indexed %s events, %s new summaries", report.embedded, report.enriched)
    return report


async def _apply(
    connection: AsyncConnection[dict[str, Any]],
    openai: AsyncOpenAI,
    model: str,
    index: AsyncIndex,
    jobs: list[dict[str, Any]],
    report: IndexReport,
) -> None:
    cursor = await connection.execute(
        """SELECT e.*, x.summary, x.topics FROM eventscout.event_occurrences e
           LEFT JOIN eventscout.event_enrichments x
               ON x.content_hash = e.content_hash AND x.prompt_version = %s
           WHERE e.id = ANY(%s)""",
        (PROMPT_VERSION, [job["event_id"] for job in jobs]),
    )
    events = {row["id"]: row for row in await cursor.fetchall()}
    now = datetime.now(UTC)
    upserts: list[tuple[dict[str, Any], EventContent, tuple[datetime, datetime]]] = []
    removed: list[str] = []
    for job in jobs:
        event = events[job["event_id"]]
        if event["content_version"] != job["content_version"]:
            continue
        content = EventContent.model_validate(
            {name: event[name] for name in EventContent.model_fields}
        )
        bounds = content.bounds()
        if (
            job["operation"] == "delete"
            or event["merged_into"] is not None
            or content.status == "cancelled"
            or bounds is None
            or bounds[1] <= now
        ):
            removed.append(str(event["id"]))
        else:
            upserts.append((event, content, bounds))
    missing = [event for event, _, _ in upserts if event["summary"] is None]
    enriched, rejected = await summarize(connection, openai, model, missing)
    report.enriched += enriched
    report.rejected += rejected
    if upserts:
        response = await openai.embeddings.create(
            model=EMBEDDING_MODEL,
            input=[
                embedding_text(content, event["summary"], event["topics"] or ())
                for event, content, _ in upserts
            ],
        )
        await index.documents.upsert(
            namespace=NAMESPACE,
            documents=[
                {
                    "_id": str(event["id"]),
                    "embedding": vector.embedding,
                    "starts_at": int(bounds[0].timestamp()),
                    "ends_at": int(bounds[1].timestamp()),
                    "region": content.region,
                    "price_status": content.price_status,
                    "location_kind": content.location_kind,
                }
                for (event, content, bounds), vector in zip(upserts, response.data, strict=True)
            ],
        )
    if removed:
        await index.documents.delete(namespace=NAMESPACE, ids=removed)
    await connection.execute(
        """UPDATE eventscout.index_jobs SET status = 'succeeded', finished_at = clock_timestamp()
           WHERE id = ANY(%s)""",
        ([job["id"] for job in jobs],),
    )
    report.embedded += len(upserts)
    report.removed += len(removed)
