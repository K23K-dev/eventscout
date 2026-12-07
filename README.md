# EventScout

Event discovery for Georgia Tech and Atlanta, built with React, TypeScript, FastAPI, and Supabase.

In development. Browsing, keyword search, AI chat search, and Google sign-in are implemented; deployment is next.

**Ask** (`/ask`) answers requests like "free jazz this weekend" from real listings. GPT-6 turns each message into a search, hybrid keyword and vector retrieval finds candidates, and a LangGraph pipeline writes a short answer whose citations are checked against them. Progress, cards, and the answer stream to the page, and follow-ups such as "only free ones" keep the earlier context. Chat needs Google sign-in through Supabase; browsing is open to everyone.

## Design docs

- [API overview](apps/api/app/README.md), with one doc per package: [ingestion](apps/api/app/ingestion/README.md), [events](apps/api/app/events/README.md), [assistant](apps/api/app/assistant/README.md)
- [Web app](apps/web/src/README.md)

## Development

Requires Node.js 22.15+ (22.x), pnpm 10.21.0, Python 3.13, and uv.

```sh
pnpm install --frozen-lockfile
uv sync --directory apps/api --locked
```

Create `apps/api/.env` and `apps/web/.env` from the `.env.example` next to each:
- **Ingestion** needs `EVENTSCOUT_DATABASE_URL` (the hosted Supabase session-pooler connection string), `EVENTSCOUT_OPENAI_API_KEY`, and `EVENTSCOUT_PINECONE_API_KEY`. The database schema is managed in Supabase. A GitHub Actions workflow runs `pnpm ingest` every six hours with the same three values from repository secrets.
- **Sign-in** needs Supabase's Google provider with `http://localhost:5173/**` and `http://127.0.0.1:5173/**` allowed as redirect URLs, `EVENTSCOUT_SUPABASE_URL` in `apps/api/.env`, and the project URL and publishable key in `apps/web/.env`.

Run `pnpm dev:api` and `pnpm dev:web` in separate terminals. Web: <http://localhost:5173> · API docs: <http://127.0.0.1:8000/docs>

## Commands

| Command | Purpose |
| --- | --- |
| `pnpm ingest` | Import events into Supabase, then summarize and tag new or changed ones (cached by content) and embed them into Pinecone |
| `pnpm ingest --reindex` | The same, but re-embed every event, after a change to how events are embedded |
| `pnpm check` | Run lint, formatting, type checks, and the web build |
