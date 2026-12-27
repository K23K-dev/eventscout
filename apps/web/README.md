# EventScout web

A React single-page app with two ways in: **Discover** to browse and filter the catalog, and **Ask** to describe what you're in the mood for and get cited picks from the AI chat. It talks only to the EventScout API, plus Supabase for Google sign-in.

Stack: React 19, React Router 7, TanStack Query, Tailwind CSS v4 with shadcn/ui, Vite, TypeScript, Prettier and ESLint (`pnpm check`).

## Layout

```
src/
├─ main.tsx       routes, query client, toaster
├─ styles.css     Tailwind theme tokens
├─ pages/         one component per route
├─ components/    app components; ui/ holds the shadcn primitives
├─ lib/           connections to outside services
│  ├─ api.ts      API types, fetch helpers, the SSE reader
│  └─ auth.ts     Supabase Google sign-in
└─ utils/         plain helpers
   ├─ cn.ts       class merging for shadcn
   ├─ format.ts   dates, times and labels, always in Atlanta time
   └─ topics.ts   the enrichment topics' labels, icons and colors
```

| Route              | Page                                                                                                                                        |
| ------------------ | ------------------------------------------------------------------------------------------------------------------------------------------- |
| `/`                | `Discover`: search, date range, Free / Georgia Tech toggles, topic, and a paged grid of cards (soonest first, or best match when searching) |
| `/events/:eventId` | `EventDetail`: picture, summary, facts, the organizer's link, Add to Google Calendar                                                        |
| `/ask`             | `Ask`: the chat                                                                                                                             |

## Design decisions

- **The URL is Discover's state.** Every filter lives in the query string, so links can be shared, the back button works, and TanStack Query caches each filter combination. Only known keys are forwarded to the API, which rejects anything else.
- **Server state lives in TanStack Query.** Queries are keyed by their inputs, with a 60-second stale time and no automatic retries; error states offer a "Try again" button.
- **Streaming without `EventSource`.** The chat endpoint needs a POST body and an `Authorization` header, which `EventSource` can't send, so `askEvents` in `src/lib/api.ts` reads Server-Sent Events from a `fetch` response stream. The page shows a status line (understanding → searching → writing), then the candidate cards, then the answer, whose numbered citations link to their cards. If the connection drops, or the page reloads mid-answer, "Try again" sends the message again.
- **The open chat lives in the tab.** `Ask` keeps one chat in `sessionStorage` under the signed-in account, so it survives visits to event pages and refreshes, and switching accounts never shows another user's chat. It also keeps the search the last answer returned and sends it with the next message, which is how follow-ups work. "New chat" clears it. An answer still streaming when you open an event keeps saving there, so it's waiting when you come back.
- **Lean sign-in.** `src/lib/auth.ts` uses `@supabase/auth-js` alone, because the full supabase-js client pushed the bundle past 500 kB. Sign-in uses the PKCE flow: the returning one-time code is removed from the address before the router sees it, then exchanged for a session, which reaches React through `useSyncExternalStore`. Browsing never needs an account, and only the chat sends a token.
- **Times are Atlanta times.** The catalog is local to Atlanta, so every date and time is formatted in America/New_York with `Intl`, whatever the visitor's timezone. Date-only values (all-day events, URL dates) are calendar days, never instants.
- **Cards with or without pictures.** Events whose calendar publishes a picture show it. The rest get a cover tinted with their topic's color and icon, so the grid stays even.
- **Keyboard and screen reader support.** Every page has a skip link. Navigation moves focus to the main content, result counts are announced politely, and each card is one link with a visible focus ring. The search field, date picker and topic selector all work with a keyboard.
- **Theme.** Always dark: Georgia Tech navy surfaces with Tech Gold for primary actions and focus. The tokens are in `src/styles.css`, and every text pairing meets WCAG AA.

## Running

`pnpm dev:web` serves the app at <http://localhost:5173> and expects the API at `http://127.0.0.1:8000`, which `VITE_API_BASE_URL` can override. Sign-in needs `VITE_SUPABASE_URL` and `VITE_SUPABASE_PUBLISHABLE_KEY` in `apps/web/.env`; both are public by design.
