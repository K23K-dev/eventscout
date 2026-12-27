import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from openai import AsyncOpenAI, OpenAIError
from pinecone import AsyncIndex, AsyncPinecone, PineconeError
from psycopg import AsyncConnection

from app.ingestion.enrichment import PROMPT_VERSION, Enrichment, listing_json, summarize
from app.ingestion.store import stage_connection
from app.models import EventContent
from app.settings import EMBEDDING_MODEL, NAMESPACE, Settings

logger = logging.getLogger(__name__)


@dataclass
class IndexReport:
    enriched: int = 0
    rejected: int = 0
    embedded: int = 0
    removed: int = 0
    errors: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class _Upsert:
    event_id: str
    content_hash: str
    content: EventContent
    bounds: tuple[datetime, datetime]
    summary: str | None
    topics: tuple[str, ...]

    def embedding_text(self, generated: dict[str, Enrichment]) -> str:
        content = self.content
        summary, topics = self.summary, self.topics
        if summary is None and (fresh := generated.get(self.content_hash)):
            summary, topics = fresh.summary, tuple(fresh.topics)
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

    def document(self, embedding: list[float]) -> dict[str, Any]:
        start, end = self.bounds
        return {
            "_id": self.event_id,
            "embedding": embedding,
            "starts_at": int(start.timestamp()),
            "ends_at": int(end.timestamp()),
            "region": self.content.region,
            "price_status": self.content.price_status,
            "location_kind": self.content.location_kind,
        }


@dataclass
class _Batch:
    upserts: list[_Upsert] = field(default_factory=list)
    removals: list[str] = field(default_factory=list)
    unsummarized: dict[str, str] = field(default_factory=dict)


async def _next_batch(connection: AsyncConnection[dict[str, Any]]) -> list[dict[str, Any]]:
    cursor = await connection.execute(
        """SELECT j.id AS job_id, j.event_id, j.content_version AS job_version,
                  j.operation, e.*, x.summary, x.topics
           FROM eventscout.index_jobs j
           LEFT JOIN eventscout.event_occurrences e ON e.id = j.event_id
           LEFT JOIN eventscout.event_enrichments x
             ON x.content_hash = e.content_hash AND x.prompt_version = %s
           WHERE j.status <> 'succeeded'
           ORDER BY j.created_at, j.id LIMIT 50""",
        (PROMPT_VERSION,),
    )
    return await cursor.fetchall()


def _plan_batch(jobs: list[dict[str, Any]], now: datetime) -> _Batch:
    batch = _Batch()
    for row in jobs:
        if row["id"] is None:
            raise KeyError(row["event_id"])
        if row["content_version"] != row["job_version"]:
            continue

        fields = {name: row[name] for name in EventContent.model_fields}
        content = EventContent.model_validate(fields)
        bounds = content.bounds()
        if (
            row["operation"] == "delete"
            or row["merged_into"] is not None
            or content.status == "cancelled"
            or bounds is None
            or bounds[1] <= now
        ):
            batch.removals.append(str(row["id"]))
            continue

        item = _Upsert(
            event_id=str(row["id"]),
            content_hash=row["content_hash"],
            content=content,
            bounds=bounds,
            summary=row["summary"],
            topics=tuple(row["topics"] or ()),
        )
        batch.upserts.append(item)
        if item.summary is None:
            batch.unsummarized[item.content_hash] = listing_json(
                row["title"], row["tags"], row["description"]
            )
    return batch


async def _write_vectors(
    openai: AsyncOpenAI,
    index: AsyncIndex,
    batch: _Batch,
    generated: dict[str, Enrichment],
) -> None:
    if batch.upserts:
        response = await openai.embeddings.create(
            model=EMBEDDING_MODEL,
            input=[item.embedding_text(generated) for item in batch.upserts],
        )

        documents = [
            item.document(vector.embedding)
            for item, vector in zip(batch.upserts, response.data, strict=True)
        ]
        await index.documents.upsert(namespace=NAMESPACE, documents=documents)

    if batch.removals:
        await index.documents.delete(namespace=NAMESPACE, ids=batch.removals)


async def run_indexing(settings: Settings) -> IndexReport:
    report = IndexReport()
    async with (
        stage_connection(settings, "search-index") as connection,
        AsyncOpenAI(api_key=settings.openai_api_key.get_secret_value()) as openai,
        AsyncPinecone(api_key=settings.pinecone_api_key.get_secret_value()) as pinecone,
        await pinecone.index(settings.pinecone_index) as index,
    ):
        while jobs := await _next_batch(connection):
            batch = _plan_batch(jobs, datetime.now(UTC))

            try:
                generated = await summarize(
                    connection, openai, settings.openai_model, batch.unsummarized
                )
                report.enriched += len(generated)
                report.rejected += len(batch.unsummarized) - len(generated)
                await _write_vectors(openai, index, batch, generated)
            except (OpenAIError, PineconeError, TimeoutError) as exc:
                report.errors.append(type(exc).__name__)
                break

            await connection.execute(
                """UPDATE eventscout.index_jobs
                   SET status = 'succeeded', finished_at = clock_timestamp()
                   WHERE id = ANY(%s)""",
                ([job["job_id"] for job in jobs],),
            )

            report.embedded += len(batch.upserts)
            report.removed += len(batch.removals)
            logger.info("Indexed %s events, %s new summaries", report.embedded, report.enriched)
    return report
