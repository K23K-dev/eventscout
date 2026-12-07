# Ingestion

Ingestion turns public event calendars into one deduplicated catalog in Postgres. It runs as `python -m app.ingestion` (`pnpm ingest`), every six hours in GitHub Actions. Each run:
1. Imports the next 90 days from every calendar.
2. Summarizes new or changed events ([enrichment](#enrichment)).
3. Updates the search index ([indexing](#indexing)).

Each stage is isolated: if one fails, the next still runs, and the command exits non-zero. Without the OpenAI and Pinecone keys, only the import runs, and the other two stages report `null`. The run prints one JSON report: records seen and issues per calendar, `unique_events` (the upcoming, scheduled events this run imported), and the enrichment and indexing counts. The workflow turns it into a step summary.

## Pipeline

```
SOURCES (sources.py)
  │  collect every calendar concurrently           adapters → SourceCollection
  ▼
newest version per event ID                       runner._collect
  │  drop older source revisions, keep the window   runner._groups
  ▼
cross-calendar matching                            matching.group_events
  │  one group per real-world event
  ▼
EventStore.upsert_group, 4 writers                 store.py
```

A Postgres advisory lock allows one import at a time, and the workflow's concurrency group keeps scheduled runs from overlapping. Events already in the catalog stay matched even when their dates move outside the window, so reschedules aren't lost.

## Adapters

`sources.py` is the registry, and the adapters live in `adapters/`. Each entry names the calendar (slug, publisher, display name, public URL) and its `collect` function. Order matters: when several calendars list the same event, the earliest one in `SOURCES` supplies the canonical details.

| Adapter | Format | Calendars |
| --- | --- | --- |
| `gatech.py` | RSS category feeds | Georgia Tech campus calendar |
| `trumba.py` | Trumba JSON, the whole window in one request, well under its 1,000-event cap | Emory |
| `localist.py` | Localist iCalendar exports | Georgia State, Kennesaw State, Agnes Scott |
| `communico.py` | Per-branch iCalendar exports, merged per library system | DeKalb and Gwinnett public libraries |
| `nature.py` | HTML month views | Trees Atlanta |
| `tribe.py` | The Events Calendar REST API | Piedmont Park, Cobb Travel & Tourism, ArtsATL |
| `carbonhouse.py` | Venue month listings + showing pages | Atlanta Symphony, Fox Theatre, State Farm Arena |
| `puppetry.py` | Month calendar, read with the publisher's 30-second delay | Center for Puppetry Arts |

Every adapter returns a `SourceCollection` (`records.py`): parsed events, records seen, and issues, such as a record that failed or an export that reached its cap. Its `issue_if_fails` turns a record that fails to download or parse into an issue. Each `ParsedEvent` carries:
- a stable `external_id`, never the date (an ID may repeat, like one show on two month pages, and the runner keeps its newest version)
- normalized `EventContent`
- the source's own revision time and a picture URL, when the calendar publishes them
- whether its source URL is a listing page shared by many events, which matching then can't treat as the event's identity

Shared code, also in `adapters/`:
- `http.py` bounds every download to 60 seconds, and fetches detail pages two at a time, half a second apart.
- `parsing.py` holds the cross-publisher rules: visible text, online/in-person detection, free/paid wording, Atlanta wall-clock times, and the months an import window touches. Every calendar publishes local times, so one `ATLANTA` timezone (in `app/models.py`) covers them.
- `icalendar_feed.py` reads iCalendar exports for the iCal-based adapters.

## Parsing policy

- **No guessing.** A record without an explicit start becomes an issue, not an event, and so does a date without a time or an end before the start. An all-day event must have clear date boundaries.
- **The event model is the last line of validation.** `EventContent` rejects impossible combinations, and `ParsedEvent` rejects an empty ID. Adapters keep only the checks that stop silently wrong data: stable IDs, time semantics, and signs that a calendar changed shape, such as a recurring event that isn't expanded into dates or a month view that starts paginating.
- **Isolated failures.** A bad record is reported and skipped. A failed page or calendar is reported in the run summary, and the other calendars still import.
- **Polite crawling.** Adapters use the publisher's advertised exports or APIs where they exist, bounded pagination, small concurrency, and any delay a publisher asks for.
- **Junk filters stay with the adapter that needs them**, because only that publisher produces the junk: registrar notices and holidays (on Localist, any all-day listing without a place), closed rehearsals, away games, and "self-guided any time" attractions.

## Matching duplicates

Several calendars often list the same event (ArtsATL reposts a GSU recital, say). `matching.py` builds exact keys for each observation and joins observations that share one, using union-find:

| Key | Joins |
| --- | --- |
| source URL + start | the same listing seen twice |
| registration URL + title + start | one ticket page shared by two listings |
| publisher + title + start + venue | one publisher's repeated posts |
| title + start + venue name of three or more words | the same event, venue spelled the same way |

Matching also reconciles with the stored catalog: a record keeps its event across runs, a rescheduled occurrence moves without merging into another event, and two catalog events merge when new evidence joins them. Joins that would be ambiguous, such as two occurrences of a series behind one URL or a moved event bridging two others, are blocked, and those occurrences stay apart.

## Writes

`EventStore.upsert_group` (`store.py`) saves one group (a real-world event and every calendar listing of it) in a single transaction. It needs no row locks: only one import runs at a time, and the matcher gives each of its writers different events.

1. **Canonical event.** It inserts or updates the canonical event from the group's primary observation.
2. **Merges.** It applies the merges the matcher decided on, refusing to merge an event into itself or into one already merged elsewhere.
3. **Source records.** It upserts each source record with its own content, picture URL and shared-listing flag.

Two triggers finish the job inside the same transaction. `version_event_content` increments `content_version` when the content hash or `merged_into` changes, and raises if content changes without a new hash, so nothing can bypass the hash. `enqueue_event_index_job` then queues each new version for [indexing](#job-queue).

## Enrichment

Enrichment writes a one-sentence summary and one to three topics for each listed event, because calendars describe events inconsistently and some barely at all. A short, uniform description and a fixed topic list give event cards that read well, the topic filter on Discover, and embeddings that capture what an event is about. It runs as the second stage of `pnpm ingest`.

### Design

- **Cached by content, so it's idempotent.** Results are stored in `event_enrichments`, keyed by `(content_hash, prompt_version)`. An event is enriched only when its current content has no enrichment for the current prompt version, so re-running, re-importing unchanged events, or two calendars listing identical content costs nothing. Changing the instructions means bumping `PROMPT_VERSION`.
- **Soonest first, capped.** Each run takes up to 500 candidates: scheduled, unmerged events that haven't ended yet, ordered by start. That bounds the cost per run, and a backlog drains over a few runs.
- **Structured output.** The model (`EVENTSCOUT_OPENAI_MODEL`, GPT-6 Luna by default) answers through the OpenAI Responses API's structured parsing into `Enrichment`. Topics come from the `Topic` list in `events/models.py`, which the web app maps to icons and colors.
- **Code still checks the output.** The summary is normalized and must be 1–300 characters, with 1–3 distinct topics. Anything else counts as `rejected` and is retried on a later run.
- **Facts stay with the listing.** The prompt asks only what happens at the event. Dates, prices, places and eligibility stay in the canonical fields, so a summary can never contradict them. The model gets the title, tags and the first 1,500 characters of the description, as data.
- **Throughput and failure.** Eight requests run at once, in chunks of 40 that are each stored in one transaction. A provider error (outage, rate limit, bad key) stops the run after the current chunk, and the next run picks up where this one left off.
- **The search index follows.** Each new enrichment requeues the event's index job, so the next indexing stage re-embeds it with its summary and topics.
- **Reported.** Its counts (`enriched`, `rejected`, input and output tokens, `errors`) go into the [run report](#ingestion).

## Indexing

Indexing keeps a Pinecone index of event embeddings in step with the catalog, so the chat can search by meaning. It runs as the third stage of `pnpm ingest`; `pnpm ingest --reindex` re-embeds everything.

### Job queue

Postgres decides what needs indexing. The `enqueue_event_index_job` trigger adds a row to `index_jobs` for every new content version of an event: `upsert`, or `delete` when the event is cancelled or merged. Enrichment requeues a job when a summary arrives. Imports never call Pinecone, so a Pinecone outage can't fail an import.

A run drains the queue:

1. **Crash recovery.** Jobs stuck in `processing` for over 15 minutes, left by a crashed run, go back to `pending`.
2. **Claiming.** It claims batches of 50 with `FOR UPDATE SKIP LOCKED`, so overlapping runs never take the same job.
3. **Deciding.** A job is skipped if its event has a newer version, which has its own job. Otherwise the event's vector is removed if the event is cancelled, merged or ended, and embedded if not.
4. **Embedding.** The batch is embedded with OpenAI `text-embedding-3-small` (1,536 dimensions, cosine) and upserted into the `events` namespace.
5. **Failures.** On a provider error, the batch's jobs back off exponentially (2, 4, 8… minutes), and after five attempts a job is parked as `failed` for inspection. The run then stops, because an outage would fail every batch.
6. **Pruning.** Finally, it deletes the vectors of events that have ended, since ending isn't a content change and queues no job.

### What gets embedded

`embedding_text` describes what an event is about, in this order: title, the enrichment summary and topics, venue, source tags, audience, and the first 6,000 characters of the description. Dates, prices and formats stay out of the text and go into metadata:

| Metadata | Used for |
| --- | --- |
| `starts_at`, `ends_at` (Unix seconds) | date-window filtering, and pruning ended events |
| `region`, `price_status`, `location_kind` | coarse filters at query time |

The metadata filters are deliberately loose, because [search](../assistant/README.md#retrieval) re-checks every exact filter in Postgres.

The index is created on first use (`dense_vector`, 1,536 dimensions). Its name comes from `EVENTSCOUT_PINECONE_INDEX` (default `eventscout`).

## Adding a calendar

1. Write a `collect(client, *, window_start, window_end) -> SourceCollection` function, reusing a family adapter when the publisher's platform is already supported.
2. Add an entry to `SOURCES`, placed by how authoritative its details are.
3. Run `pnpm ingest --source <slug>` and read the report.
