# EventScout API

The backend keeps a catalog of upcoming events around Georgia Tech and Atlanta current, and serves it to the web app as a filterable list and through an AI chat.

Postgres (hosted on Supabase) is the only source of truth. Everything else derives from it and can be rebuilt: the Pinecone vectors, the AI summaries and the chat answers.

## How data moves

```
public calendars ──ingestion──▶ Postgres ◀──enrichment── OpenAI (summaries, topics)
                                   │
                         index_jobs (queued by a trigger)
                                   │
                                indexing ──▶ OpenAI embeddings ──▶ Pinecone

browser ──GET /api/events──────────▶ events      (read-only SQL)
browser ──POST /api/turns (SSE)────▶ assistant ──▶ search (Postgres + Pinecone) ──▶ OpenAI
```

Only the scheduled import writes events. The API process reads the catalog and stores chat history.

## Packages

| Package | Responsibility |
| --- | --- |
| [`ingestion/`](ingestion/README.md) | `pnpm ingest`: read the calendars, recognize the same event across them and store it, then write summaries and topics (cached by content) and keep the Pinecone index in step through a job queue |
| [`events/`](events/README.md) | The public catalog: filters, SQL queries, and the `/api/events` routes |
| [`assistant/`](assistant/README.md) | The LangGraph chat pipeline, the hybrid retrieval that fuses keyword and vector rankings, its streaming endpoint, sign-in, and chat history |

Top-level modules:
- `main.py` builds the FastAPI app: CORS, `/health`, and the two routers. It starts without any external service.
- `settings.py` reads configuration from `EVENTSCOUT_*` environment variables or `apps/api/.env`.
- `database.py` opens one autocommit psycopg connection per caller, with dict rows. The code that writes owns its transactions.
- `models.py` holds [the event model](#the-event-model) every package shares.

## The event model

`models.py` defines what an event is, and [ingestion](ingestion/README.md#writes) writes it to Postgres. The schema itself lives in Supabase, in the `eventscout` schema, with row-level security on every table.

Two levels keep "what each calendar said" apart from "what we show".

| Table | One row per | Holds |
| --- | --- | --- |
| `sources` | calendar | slug, publisher, display name, public URL |
| `source_records` | calendar listing | that calendar's own normalized content, a small `raw_payload` with its picture URL and shared-listing flag, and when it was observed. Unique on `(source_id, external_id)`. |
| `event_occurrences` | real-world event | the canonical content shown to users, `content_hash`, `content_version`, and `merged_into` |

Several source records can point at one occurrence, which is how duplicates across calendars become one event. When two occurrences turn out to be the same event, one is merged into the other: its records move to the survivor, and it keeps `merged_into`, so old links still resolve.

### `EventContent`

`EventContent` is the normalized content every adapter produces and every reader receives. It is frozen and strict (`extra="forbid"`), and it validates what adapters shouldn't have to repeat:

- A title is required. Labels (`tags`, `audience`) are trimmed, deduplicated and sorted.
- An event is either timed (`starts_at`, optional later `ends_at`) or all-day (`start_date`, exclusive `end_date`), never both.
- Timestamps must carry a timezone and are stored in UTC. `timezone` must be a real IANA zone; it defaults to America/New_York, and `region` defaults to Atlanta.
- A title that opens with "Cancelled" marks the event cancelled, whatever the feed's status says.

`content_hash` is a SHA-256 of the normalized content, so unchanged content is detectable without comparing fields.

## Conventions

- **Async throughout:** psycopg 3, httpx, and the async OpenAI and Pinecone clients. On Windows, psycopg needs a selector event loop; the CLI sets one, and the dev server runs uvicorn with `--reload` for the same reason.
- **The database enforces what it can.** Unique source identities, one running chat turn per conversation, content versioning, and index-job queueing live in constraints and triggers, not only in Python.
- **Failures are contained.** A failing calendar, stage or chat answer never takes the rest down, and an unavailable catalog returns 503 instead of a stack trace. CLI errors print only the exception type, so connection details stay out of the public workflow log.
- **Listings are data.** Calendar text reaches a model only inside labelled developer messages, with instructions never to follow anything in them.
- **Checks:** strict mypy, ruff, and `ruff format` (`pnpm check:api`). Behavior is verified with live runs, not a test suite.
