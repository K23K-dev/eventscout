# EventScout API

The backend keeps a catalog of upcoming events around Georgia Tech and Atlanta current, and serves it to the web app as a filterable list and through an AI chat.

Postgres (hosted on Supabase) is the only source of truth. Everything else derives from it and can be rebuilt: the Pinecone vectors and the AI summaries.

## How data moves

```
public calendars ──ingestion──▶ Postgres
                                   │
                         index_jobs (queued by a trigger)
                                   │
                                indexing ──▶ OpenAI: summaries (saved to Postgres), embeddings
                                   │
                                   ▼
                                Pinecone

browser ──GET /api/events──────────▶ events      (read-only SQL)
browser ──POST /api/turns (SSE)────▶ assistant ──▶ search (Postgres + Pinecone) ──▶ OpenAI
```

Only the scheduled ingestion run writes to the database. The API process only reads it.

## Code map

Source paths are relative to `apps/api/app/`. The ingestion and chat sections use filenames relative to `ingestion/` and `assistant/`, respectively.

- `ingestion/`: `pnpm ingest`. It reads the calendars, recognizes the same event across them and stores it ([ingestion](#ingestion)), then keeps the Pinecone index in step, writing summaries and topics for what it embeds ([search index](#search-index)).
- `events/`: the public catalog's filters, SQL and `/api/events` routes ([catalog API](#catalog-api)).
- `assistant/`: the LangGraph chat pipeline, the hybrid retrieval that fuses keyword and vector rankings, its streaming endpoint, and sign-in ([AI chat](#ai-chat)).
- `main.py` builds the FastAPI app: CORS, `/health`, and the two routers. It connects to no external service at startup.
- `settings.py` reads configuration from `EVENTSCOUT_*` environment variables or `apps/api/.env`. The database URL and the OpenAI and Pinecone keys are required, and a blank value counts as missing, so the API and `pnpm ingest` stop at startup without one; the error names the setting, never a value. Its `connect()` opens one autocommit psycopg connection per caller, with dict rows; the code that writes owns its transactions.
- `models.py` holds [the event model](#the-event-model) every package shares.

## The event model

`models.py` defines what an event is, and [ingestion](#writes) writes it to Postgres. The schema itself lives in Supabase, in the `eventscout` schema, with row-level security on every table. The catalog API reads events through one view, `event_cards` ([catalog API](#catalog-api)).

Two levels keep "what each calendar said" apart from "what we show".

| Table | One row per | Holds |
| --- | --- | --- |
| `sources` | calendar | slug, publisher, public URL |
| `source_records` | calendar listing | its `external_id`, a small `raw_payload` with its picture URL, and when it was last observed. Unique on `(source_id, external_id)`. |
| `event_occurrences` | real-world event | the canonical content shown to users, `content_hash`, `content_version`, and `merged_into` |

Several source records can point at one occurrence, which is how duplicates across calendars become one event. When two occurrences turn out to be the same event, one is merged into the other: its records move to the survivor, and it keeps `merged_into`, so old links still resolve.

`EventContent` is the normalized content every adapter produces and every reader receives. It is frozen and strict (`extra="forbid"`), and it validates what adapters shouldn't have to repeat:

- A title is required. Labels (`tags`, `audience`) are trimmed, deduplicated and sorted.
- An event is either timed (`starts_at`, optional later `ends_at`) or all-day (`start_date`, exclusive `end_date`), never both.
- Timestamps must carry a timezone and are stored in UTC. `timezone` must be a real IANA zone; it defaults to America/New_York, and `region` defaults to Atlanta.
- A title that opens with "Cancelled" marks the event cancelled, whatever the feed's status says.

`content_hash` is a SHA-256 of the normalized content, so unchanged content is detectable without comparing fields.

## Ingestion

`python -m app.ingestion` (`pnpm ingest`) runs every six hours in GitHub Actions. Each run imports the next 90 days from every calendar, then updates the [search index](#search-index), summarizing new or changed events on the way.

The two stages are isolated: if the import fails, indexing still runs, and the command exits non-zero. The run prints one JSON report: records seen and issues per calendar, `unique_events` (the upcoming, scheduled events this run imported), and the indexing counts, summaries included. The workflow turns it into a step summary.

```
SOURCES (sources.py)
  │  collect every calendar concurrently           adapters → SourceCollection
  ▼
last copy per event ID                            importer._collect
  │  keep the window and already-stored events      importer._groups
  ▼
cross-calendar matching                            matching.group_events
  │  one group per real-world event
  ▼
EventStore.upsert_group, 4 writers                 store.py
```

A Postgres advisory lock allows one import at a time, and the workflow's concurrency group keeps scheduled runs from overlapping. Events already in the catalog stay matched even when their dates move outside the window, so reschedules aren't lost.

### Calendars

`sources.py` is the registry, and the adapters live in `adapters/`. Each entry names the calendar (slug, publisher, public URL) and its `collect` function. Order matters: when several calendars list the same event, the earliest one in `SOURCES` supplies the canonical details.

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

Every adapter returns a `SourceCollection` (`records.py`): parsed events, records seen, and issues, such as a record or page that failed. Its `issue_if_fails` turns a record that fails to download or parse into an issue. Each `ParsedEvent` carries a stable `external_id` (never the date: an ID may repeat, like one show on two month pages, and the importer keeps its last copy), normalized `EventContent`, a picture URL when the calendar publishes one, and whether its source URL is a listing page shared by many events, which matching then can't treat as the event's identity.

The code adapters share lives in `adapters/parsing.py`. Downloads are bounded to 60 seconds, a page that times out is retried once, and detail pages are fetched two at a time, half a second apart. The cross-publisher rules cover visible text, online/in-person detection, free/paid wording, Atlanta wall-clock times, and the months an import window touches; every calendar publishes local times, so one `ATLANTA` timezone (in `apps/api/app/models.py`) covers them. It also reads iCalendar exports for the iCal-based adapters.

### Parsing policy

- **No guessing.** A record without an explicit start becomes an issue, not an event, and so does a date without a time or an end before the start. An all-day event must have clear date boundaries.
- **The event model is the last line of validation.** `EventContent` rejects impossible combinations, and `ParsedEvent` rejects an empty ID. Adapters keep only the checks that stop silently wrong data: stable IDs, time semantics, and signs that a calendar changed shape, such as a recurring event that isn't expanded into dates or a month view that starts paginating.
- **Isolated failures.** A bad record is reported and skipped. A failed page or calendar is reported in the run summary, and the other calendars still import.
- **Polite crawling.** Adapters use the publisher's advertised exports or APIs where they exist, bounded pagination, small concurrency, and any delay a publisher asks for.
- **Junk filters stay with the adapter that needs them**, because only that publisher produces the junk: registrar notices and holidays (on Localist, any all-day listing without a place), closed rehearsals, away games, and "self-guided any time" attractions.

### Matching duplicates

Several calendars often list the same event (ArtsATL reposts a GSU recital, say). `matching.py` builds exact keys for each listing and joins listings that share one, using union-find:

| Key | Joins |
| --- | --- |
| source URL + start | the same listing seen twice |
| registration URL + title + start | one ticket page shared by two listings |
| calendar + title + start + venue | one calendar's repeated posts |
| title + start + venue name of three or more words | the same event, venue spelled the same way |
| stored event | listings already saved under one event, so a rescheduled listing stays with it |

Only this run's listings are grouped. A listing keeps its event across runs through its calendar ID, so a new listing joins a stored event only when a calendar already linked to it is in the same run; otherwise the two merge on the next full run.

### Writes

`EventStore.upsert_group` (`store.py`) saves one group (a real-world event and every calendar listing of it) in a single transaction. It needs no row locks: only one import runs at a time, and each stored event lands in exactly one group, so the 4 writers never share an event, and what the import loaded at the start stays accurate.

1. **Canonical event.** Before collecting, the import loads every stored listing's event and content hash, so each group arrives knowing its stored events and saving it needs no lookup query. The event of the highest-priority listing that is already stored becomes the group's event; with none stored, a new event is inserted. Its content comes from the highest-priority listing whenever the hash differs.
2. **Merges.** Any other stored events in the group are merged into it: their records move over, and they keep `merged_into`, so old links still resolve.
3. **Listings.** One `INSERT … ON CONFLICT (source_id, external_id)` writes every listing's record, with its picture URL and observation time.

Two triggers finish the job inside the same transaction. `version_event_content` increments `content_version` when the content hash or `merged_into` changes, and raises if content changes without a new hash, so nothing can bypass the hash. `enqueue_event_index_job` then queues each new version for [indexing](#job-queue).

### Adding a calendar

1. Write a `collect(client, *, window_start, window_end) -> SourceCollection` function, reusing a family adapter when the publisher's platform is already supported.
2. Add an entry to `SOURCES`, placed by how authoritative its details are.
3. Run `pnpm ingest` and read that calendar's line in the report.

## Search index

Indexing, the second stage of `pnpm ingest`, keeps a Pinecone index of event embeddings in step with the catalog, so the chat can search by meaning.

### Job queue

Postgres decides what needs indexing. The `enqueue_event_index_job` trigger adds a row to `index_jobs` for every new content version of an event: `upsert`, or `delete` when the event is cancelled or merged. Imports never call Pinecone, so a Pinecone outage can't fail an import.

A run works through the unfinished jobs, oldest first, in batches of 50:

1. **Deciding.** A job is skipped if its event has a newer version, which has its own job. Otherwise the event's vector is removed if the event is cancelled, merged or ended, and embedded if not.
2. **Summarizing.** Events about to be embedded without a summary for the current prompt version get one first ([summaries](#summaries)).
3. **Embedding.** The batch is embedded with OpenAI `text-embedding-3-small` (1,536 dimensions, cosine) and upserted into the `events` namespace.
4. **Failures.** A provider error stops the run, because an outage would fail every batch; the unfinished jobs wait for the next run. The workflow's concurrency group keeps two runs from working the queue at once.

An event that ends without a content change keeps its vector, but searches filter it out by date. To re-embed everything after changing what gets embedded, or to summarize again after bumping `PROMPT_VERSION`, reopen every job: `UPDATE eventscout.index_jobs SET status = 'pending'`.

### Summaries

Calendars describe events inconsistently, and some barely at all. So each listed event gets a one-sentence summary and one to three topics: event cards read well, Discover gets its topic filter, and embeddings capture what an event is about. They're written just before an event is embedded, so its vector always includes them.

- **Cached by content, so it's idempotent.** Results are stored in `event_enrichments`, keyed by `(content_hash, prompt_version)`. An event is summarized only when its current content has no summary for the current prompt version, so re-running, re-importing unchanged events, or two calendars listing identical content costs nothing. Changing the instructions means bumping `PROMPT_VERSION` and reopening the jobs.
- **Only what indexing embeds.** Summaries are written for scheduled, unmerged events that haven't ended, as their index jobs come up, so a run pays only for new or changed events.
- **Structured output.** The model (`EVENTSCOUT_OPENAI_MODEL`, GPT-6 Luna by default) answers through the OpenAI Responses API's structured parsing into `Enrichment`. Topics come from the shared `Topic` list in `models.py`, which the web app maps to icons and colors.
- **Code still checks the output.** The summary is normalized and must be 1–300 characters, with 1–3 distinct topics. Anything else counts as `rejected`: the event is embedded without a summary, and it's tried again when its content changes.
- **Facts stay with the listing.** The prompt asks only what happens at the event. Dates, prices, places and eligibility stay in the canonical fields, so a summary can never contradict them. The model gets the title, tags and the first 1,500 characters of the description, as data.
- **Throughput and failure.** Eight requests run at once for each batch, and the summaries that succeed are stored in one transaction. A provider error (outage, rate limit, bad key) still stores those, then stops the run, so the next run only asks for what's missing. The counts (`enriched`, `rejected`) go into the run report.

### What gets embedded

`embedding_text` describes what an event is about, in this order: title, the summary and topics, venue, source tags, audience, and the first 6,000 characters of the description. Dates, prices and formats stay out of the text and go into metadata:

| Metadata | Used for |
| --- | --- |
| `starts_at`, `ends_at` (Unix seconds) | date-window filtering, which also hides ended events |
| `region`, `price_status`, `location_kind` | coarse filters at query time |

The metadata filters are deliberately loose, because [search](#retrieval) re-checks every exact filter in Postgres. Create the index once in Pinecone (`dense_vector`, 1,536 dimensions, cosine). Its name comes from `EVENTSCOUT_PINECONE_INDEX` (default `eventscout`). Indexing and retrieval share the `EMBEDDING_MODEL` and `NAMESPACE` constants in `settings.py`.

## Catalog API

The public, read-only catalog. The web app's Discover and event pages use it, and so does the chat when it hydrates search results from Postgres.

| Route | Returns |
| --- | --- |
| `GET /api/events` | One page of upcoming events matching `EventFilters`, with the total |
| `GET /api/events/{id}` | One event, including past or cancelled ones. A merged event's ID resolves to the event it was merged into. |

`EventFilters` (`events/schemas.py`) validates the query string and rejects unknown parameters:

| Parameter | Meaning |
| --- | --- |
| `q` | Keywords; supports quoted phrases and `or` (Postgres `websearch_to_tsquery`) |
| `date_from`, `date_to` | A window of America/New_York calendar dates. The end is exclusive; the default is today plus 30 days, and the maximum is 90 days. |
| `region`, `price_status`, `location_kind` | Exact matches on the normalized fields |
| `topic` | Events whose summary has that topic |
| `page`, `page_size` | Offset pagination, up to 100 per page |

The catalog reads one view, `eventscout.event_cards`, and `EventRepository` (`events/repository.py`) filters it:

- **The `event_cards` view** (in Supabase) has one row per listed event: its fields plus `sources`, the calendars listing it (for "Listed by" links), the latest `summary` and `topics`, the newest picture any listing published as `image_url`, and `starts`/`ends`. Events with no listing, which includes every merged event, never appear in it.
- **Overlap, not start.** A window matches every scheduled, unmerged event that overlaps it, so ongoing exhibitions appear. All-day dates are read in each event's own timezone, and a timed event without an end matches if it starts inside the window.
- **Ordering:**
  1. keyword rank, when there are keywords: `ts_rank_cd` over a weighted, generated `search_document` (title, then venue, then description)
  2. events starting in the window before ones already running, so months-long exhibitions don't fill the first page
  3. start time, then ID, which keeps paging stable
- **Plain conditions.** `_where` adds one condition per filter, and the count and the page share them, so the total counts exactly what's listed.
- **For the chat,** `get_many` re-applies every filter to a set of IDs, which is how [search](#retrieval) drops vector hits that don't qualify.

Each request opens its own connection. A 5-second statement timeout and an 8-second overall timeout keep a slow database from tying up the server. Any database failure becomes a 503, which the web app shows as a retryable state. `EventResponse` is `EventContent` plus `id`, `sources`, `summary`, `topics` and `image_url`: the same shape the chat streams in its event cards.

## AI chat

The chat behind `/ask`. A request such as "free jazz this weekend" gets a short answer citing real events from the catalog, streamed as it's produced, and follow-ups such as "only free ones" refine the same search.

The design rule: **Postgres supplies every fact; the model only chooses and explains.** The model sees nothing but numbered candidates from the catalog, and code checks its citations before anything is shown.

### Pipeline (LangGraph)

```
START ─▶ parse ──clarification──▶ END
           │
           ▼
        retrieve ─▶ explain ─▶ validate ─▶ END
```

- **parse** (`intent.py`): GPT-6 Luna gets the current search as data and returns a `SearchIntent`: the complete `SearchState` after this message (query and keywords, including any venue named, first and last day, region, price and format), copying whatever the message doesn't change so earlier constraints carry over, or a clarification question when the message can't become a search, such as a greeting. The model works out dates like "this weekend" from today's date in Atlanta, which its instructions give, and code caps the window at 90 days.
- **retrieve** finds 8 candidates with [hybrid search](#retrieval).
- **explain** sends the search and the numbered candidates to the model as data, each with its title, time, place, format, price, audience, publisher and a description excerpt. The model writes 2–4 sentences citing candidates as `[n]`, and says plainly when nothing matched, offering at most two alternatives.
- **validate** is plain code. It renumbers citations to match the cards shown, up to five. If drafting fails, comes back empty, or cites a candidate that doesn't exist, the user still gets the matching cards with a short note.

### Retrieval

`search_events` (`retrieval.py`) finds the events that best match a description, under hard filters, using both keywords and meaning:

```
SearchState: query, keywords, filters
  ├─ keyword ranking ── Postgres full-text search (EventRepository.search, ranked by ts_rank_cd)
  └─ vector ranking ─── OpenAI embedding of the query ─▶ Pinecone ANN with a metadata filter
             │
   reciprocal rank fusion (k = 60)
             │
   hydrate from Postgres with every exact filter (EventRepository.get_many)
             │
   collapse repeated listings ─▶ top N
```

1. **Two rankings, gathered concurrently.** Keyword search catches exact names, like a band or a speaker. Vector search catches paraphrases ("something with live music" → a jazz brunch). Each returns up to 30 IDs.
2. **Fusion by rank, not score.** Reciprocal rank fusion adds `1 / (60 + rank)` from each list, because the two engines' scores aren't comparable. An event both engines rank highly wins.
3. **Postgres has the last word.** Pinecone's metadata filter is a loose superset: date overlap plus region, price and format. Hydrating the fused IDs through `get_many` re-applies every exact filter and drops events that have since ended, been cancelled, or been merged, so a stale vector can never put an ineligible event in front of a user.
4. **One card per real event.** `distinct` keeps the best-ranked of listings with the same title at the same time, or the same title at the same venue. Dates are stripped from titles first, so the sessions of a series collapse too.

If embedding or Pinecone fails, the vector ranking comes back empty, a warning is logged, and the search continues on keywords alone. With no query at all, the filters alone apply and events come back soonest first.

### Streaming endpoint

`POST /api/turns` (`router.py`) streams each graph node's update as Server-Sent Events:

| Event | When |
| --- | --- |
| `status` | `understanding`, then `searching`, then `writing` |
| `results` | Candidate cards as soon as retrieval ends, before the answer is written |
| `answer` | The reply, the cited cards, or a clarification or note, plus the search to send back with a follow-up. The stream ends after it. |
| `error` | Sent instead of `answer` when the turn fails |

Before streaming starts, the `signed_in` dependency raises whatever fits a status code: 401 without a valid sign-in, and 503 when sign-in isn't configured. A malformed message or search gets a 422. Each server process writes at most two answers at once. Each answer opens its own database connection and OpenAI and Pinecone clients, so the API starts without them and an outage shows up as a failed answer.

### Follow-ups and sign-in

Nothing about a chat is stored on the server. Each answer carries its `SearchState`, the browser sends it back with the next message, and the model starts from it, so "only free ones" refines the last search. The request model caps that state at 2 KB.

Only signed-in users can ask, which keeps AI spending to known accounts. The `signed_in` dependency checks the Supabase access token's ES256 signature against the project's published keys, plus issuer, audience and expiry.

Listing text and earlier searches reach the model only as labelled data. Structured outputs (`SearchIntent`, `Draft`) are parsed and validated, never executed. Event facts come from the cards, which the web app renders from catalog data, and the reply is rendered as plain text with citation links, never as HTML.

## Conventions

- **Async throughout:** psycopg 3, httpx, and the async OpenAI and Pinecone clients. On Windows, psycopg needs a selector event loop; the CLI sets one, and the dev server runs uvicorn with `--reload` for the same reason.
- **The database enforces what it can.** Unique source identities, content versioning, and index-job queueing live in constraints and triggers, not only in Python.
- **Failures are contained.** A failing calendar, stage or chat answer never takes the rest down, and an unavailable catalog returns 503 instead of a stack trace. CLI errors print only the exception type, so connection details stay out of the public workflow log.
- **Listings are data.** Calendar text reaches a model only inside labelled developer messages, with instructions never to follow anything in them.
- **Checks:** strict mypy, ruff, and `ruff format` (`pnpm check:api`). The packages are plain folders without `__init__.py`, so mypy runs with `explicit_package_bases` to name modules from `apps/api` (`app.events.router`, not `router`). Behavior is verified with live runs, not a test suite.
