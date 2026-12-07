# Assistant

The AI chat behind `/ask`. A request such as "free jazz this weekend" gets a short answer citing real events from the catalog, streamed as it's produced, and follow-ups such as "only free ones" refine the same search.

The design rule: **Postgres supplies every fact; the model only chooses and explains.** The model sees nothing but numbered candidates from the catalog, and code checks its citations before anything is shown.

## Pipeline (LangGraph)

```
START ─▶ parse ──clarification──▶ END
           │
           ▼
        retrieve ◀───────────────── one broader search, if nothing fit
           │                               │
           ▼                               │
        explain ◀── fix citations ──┐      │
           │                        │      │
           ▼                        │      │
        validate ───────────────────┴──────┴─▶ END
```

- **parse** (`intent.py`): GPT-6 Luna turns the message into a `SearchIntent` holding only what this message changes: the query and keywords (including any venue named), a date phrase, region, price and format, or a clarification question when the message can't become a search, such as a greeting. Code merges it into the conversation's `SearchState`, so unmentioned constraints carry over. Dates like "this weekend" resolve in code against today in Atlanta, capped at 90 days; the model never computes dates.
- **retrieve** finds 8 candidates with [hybrid search](#retrieval), in a read-only snapshot transaction.
- **explain** sends the search and the numbered candidates to the model as data, each with its title, time, place, format, price, audience, publisher and a description excerpt. The model writes 2–4 sentences citing candidates as `[n]`, says whether anything matched, and may suggest a broader search when nothing fits.
- **validate** is plain code:
  - Out-of-range citations send the draft back to explain once, with the problem stated.
  - When nothing matched, at most two alternatives are allowed.
  - When nothing was cited and the suggested broader search hasn't been tried, the graph loops back to retrieve once.
  - Citations are renumbered to match the cards shown, up to five.
  - If drafting fails outright, the user still gets the matching cards with a short note.

`run_turn` streams each node's state update, which is how the endpoint reports progress.

## Retrieval

Hybrid retrieval for the chat: find the events that best match a description, under hard filters, using both keywords and meaning. It is one function, `search_events` (`retrieval.py`).

### How a query runs

```
query + keywords + EventFilters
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

## Streaming endpoint

`POST /api/turns` (`router.py`) answers with Server-Sent Events:

| Event | When |
| --- | --- |
| `turn` | At once: the conversation and turn IDs. The first message creates the conversation. |
| `status` | `understanding`, then `searching` (with the broader phrase on a second search), then `writing` |
| `results` | Candidate cards as soon as retrieval ends, before the answer is written |
| `answer` | The reply, the cited cards, or a clarification or note |
| `done` / `error` | End of the stream |

Before streaming starts, the `start_turn` dependency raises whatever fits a status code: 401 without sign-in, 404 for an unknown conversation, 409 while an answer is already being written in it, and 503 when AI isn't configured.

The answer is written in a background task that outlives the request, and the stream only relays it through a queue, so closing the tab or refreshing mid-answer doesn't lose it. Each server process writes at most two answers at once. Each answer opens its own OpenAI and Pinecone clients, so the API starts without either service and an outage shows up as a failed answer.

## Conversations

`store.py` keeps `conversations` and `turns`, with every query scoped to the owner: the user ID from a verified Supabase access token. `auth.py` checks its ES256 signature against the project's published keys, plus issuer, audience and expiry.

- A turn moves `running` → `done` or `failed`, and stores the search state, the cited event IDs, and the reply, clarification or note. A follow-up starts from the search state of the latest answered turn.
- A unique partial index allows one running turn per conversation. A running turn older than two minutes counts as abandoned and is marked failed when the next message arrives.
- History: `GET /api/conversations` (the 50 most recent), `GET /api/conversations/{id}` (turns with their event cards, re-read from the catalog), and `DELETE /api/conversations/{id}`.

## Safety

Listing text and earlier searches reach the model only as labelled data ([listings are data](../README.md#conventions)). Structured outputs (`SearchIntent`, `Draft`) are parsed and validated, never executed. Event facts come from the cards, which the web app renders from catalog data, and the reply is rendered as plain text with citation links, never as HTML.
