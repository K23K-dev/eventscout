import { ArrowUp, LoaderCircle, Plus } from 'lucide-react'
import {
  createElement,
  useEffect,
  useMemo,
  useRef,
  useState,
  useSyncExternalStore,
  type FormEvent,
  type ReactNode,
} from 'react'
import { askEvents, type Answer as AnswerData, type Event, type Stage } from '@/lib/api'
import { signIn, useSession } from '@/lib/auth'
import { Answer } from '@/components/Answer'
import { EventCard } from '@/components/EventCard'
import { Button } from '@/components/ui/button'
import { topics } from '@/utils/topics'

const stages: Record<Stage, string> = {
  understanding: 'Understanding your question…',
  searching: 'Searching events…',
  writing: 'Writing an answer…',
}
const suggestions: [string, string][] = [
  ['Free jazz this weekend', 'music'],
  ['Robotics talks at Georgia Tech', 'technology'],
  ['Something fun to do with kids tomorrow', 'family and kids'],
  ['Volunteering outdoors this Saturday', 'volunteering'],
]
const page = crypto.randomUUID()

interface Exchange {
  id: string
  page: string
  message: string
  stage: Stage
  results: Event[]
  answer?: AnswerData
  error?: string
}

interface Chat {
  search?: unknown
  exchanges: Exchange[]
}

function readChat(stored: string | null): Chat {
  try {
    return JSON.parse(stored ?? '') as Chat
  } catch {
    return { exchanges: [] }
  }
}

function saveChat(key: string, change: (chat: Chat) => Chat) {
  sessionStorage.setItem(key, JSON.stringify(change(readChat(sessionStorage.getItem(key)))))
  window.dispatchEvent(new CustomEvent('chat'))
}

function subscribe(listener: () => void) {
  window.addEventListener('chat', listener)
  return () => window.removeEventListener('chat', listener)
}

function answering(exchange?: Exchange) {
  return !!exchange && !exchange.answer && !exchange.error && exchange.page === page
}

export function Ask() {
  const session = useSession()
  const key = `eventscout-chat-${session?.user.id}`
  const stored = useSyncExternalStore(subscribe, () => sessionStorage.getItem(key))
  const chat = useMemo(() => readChat(stored), [stored])
  const [draft, setDraft] = useState('')
  const endRef = useRef<HTMLDivElement>(null)
  const last = chat.exchanges.at(-1)
  const streaming = answering(last)
  const empty = !chat.exchanges.length
  const live = streaming ? last?.id : undefined

  useEffect(() => {
    if (live) endRef.current?.scrollIntoView({ block: 'end', behavior: 'smooth' })
  }, [live])

  async function send(message: string) {
    const text = message.trim()
    if (!text || streaming || !session) return
    setDraft('')
    let exchange: Exchange = {
      id: crypto.randomUUID(),
      page,
      message: text,
      stage: 'understanding',
      results: [],
    }
    saveChat(key, current => ({
      ...current,
      exchanges: [...current.exchanges.filter(item => item.answer), exchange],
    }))
    const show = (changes: Partial<Exchange>) => {
      exchange = { ...exchange, ...changes }
      saveChat(key, current => ({
        ...current,
        exchanges: current.exchanges.map(item => (item.id === exchange.id ? exchange : item)),
      }))
    }
    try {
      await askEvents({ message: text, search: chat.search }, event => {
        switch (event.type) {
          case 'status':
            show({ stage: event.stage })
            break
          case 'results':
            show({ results: event.events })
            break
          case 'answer':
            saveChat(key, current => ({ ...current, search: event.search }))
            show({
              results: [],
              answer: {
                reply: event.reply,
                cards: event.cards,
                clarification: event.clarification,
                note: event.note,
              },
            })
            break
          case 'error':
            show({ error: event.message })
            break
        }
      })
      if (!exchange.answer && !exchange.error) {
        show({ error: 'The connection dropped before the answer finished.' })
      }
    } catch (error) {
      show({
        error: error instanceof Error ? error.message : 'Something went wrong. Please try again.',
      })
    }
  }

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    void send(draft)
  }

  if (session === null) {
    return (
      <main
        id="main"
        tabIndex={-1}
        className="flex flex-1 flex-col items-center justify-center gap-3 py-16 text-center focus:outline-none"
      >
        <title>Ask about events · EventScout</title>
        <h1 className="text-xl font-semibold tracking-tight">Ask about events</h1>
        <p className="max-w-sm text-sm text-muted-foreground">
          Sign in with Google to get picks from real listings, each linked to its event.
        </p>
        <Button className="mt-2" onClick={() => void signIn()}>
          Sign in with Google
        </Button>
      </main>
    )
  }

  return (
    <main
      id="main"
      tabIndex={-1}
      className="mx-auto flex w-full max-w-3xl flex-1 flex-col focus:outline-none"
    >
      <title>Ask about events · EventScout</title>
      {!empty && (
        <div className="flex justify-end pt-4">
          <Button
            variant="ghost"
            size="sm"
            disabled={streaming}
            onClick={() => saveChat(key, () => ({ exchanges: [] }))}
          >
            <Plus aria-hidden="true" /> New chat
          </Button>
        </div>
      )}

      {empty && session ? (
        <div className="flex flex-1 flex-col items-center justify-center py-12 text-center">
          <div className="flex size-10 items-center justify-center rounded-lg border bg-card">
            <img src="/favicon.svg?v=4" alt="" className="size-5" width="20" height="20" />
          </div>
          <h1 className="mt-5 text-2xl font-semibold tracking-tight sm:text-3xl">
            What are you in the mood for?
          </h1>
          <p className="mt-2 max-w-md text-sm text-muted-foreground">
            Ask in plain words. Answers come from real listings with a link to every event, and you
            can follow up with things like “only free ones.”
          </p>
          <div className="mt-8 grid w-full max-w-xl grid-cols-1 gap-2 sm:grid-cols-2">
            {suggestions.map(([text, topic]) => {
              const { icon, color } = topics[topic]!
              return (
                <Button
                  key={text}
                  variant="outline"
                  className="h-auto justify-start gap-2.5 px-3 py-2.5 text-left font-normal whitespace-normal text-muted-foreground hover:text-foreground"
                  onClick={() => void send(text)}
                >
                  {createElement(icon, { style: { color }, 'aria-hidden': true })} {text}
                </Button>
              )
            })}
          </div>
        </div>
      ) : (
        <h1 className="sr-only">Ask about events</h1>
      )}

      <ol className="space-y-8 pt-6 pb-4" aria-label="Conversation">
        {chat.exchanges.map(exchange => (
          <li key={exchange.id} className="space-y-4" aria-busy={answering(exchange)}>
            <Message text={exchange.message} />
            <Reply>
              {exchange.answer ? (
                <Answer id={exchange.id} answer={exchange.answer} backTo="/ask" />
              ) : !answering(exchange) ? (
                <div
                  role="alert"
                  className="flex flex-wrap items-center gap-x-3 gap-y-1 rounded-lg border border-destructive/30 bg-destructive/10 px-3.5 py-2.5 text-sm text-red-300"
                >
                  {exchange.error ?? 'This answer didn’t finish.'}
                  <button
                    type="button"
                    onClick={() => void send(exchange.message)}
                    className="cursor-pointer font-medium text-red-200 underline underline-offset-4"
                  >
                    Try again
                  </button>
                </div>
              ) : (
                <div className="space-y-3">
                  <Status text={stages[exchange.stage]} />
                  {exchange.results.length > 0 && (
                    <div>
                      <p className="mb-2 text-xs text-muted-foreground">Possible matches</p>
                      <div className="grid grid-cols-1 gap-2 opacity-60">
                        {exchange.results.map(event => (
                          <EventCard key={event.id} event={event} backTo="/ask" />
                        ))}
                      </div>
                    </div>
                  )}
                </div>
              )}
            </Reply>
          </li>
        ))}
      </ol>

      <div className="sticky bottom-0 z-20 -mx-2 mt-auto bg-linear-to-t from-background from-70% px-2 pt-6 pb-4">
        <form
          onSubmit={submit}
          className="flex items-center gap-2 rounded-xl border bg-card p-1.5 pl-4 shadow-lg shadow-black/20 transition-[color,box-shadow] focus-within:border-ring/60 focus-within:ring-[3px] focus-within:ring-ring/20"
        >
          <label htmlFor="ask-input" className="sr-only">
            Ask about events
          </label>
          <input
            id="ask-input"
            value={draft}
            onChange={event => setDraft(event.target.value)}
            maxLength={500}
            autoComplete="off"
            placeholder={empty ? 'Ask about events…' : 'Ask a follow-up…'}
            className="h-9 min-w-0 flex-1 bg-transparent text-sm outline-none placeholder:text-muted-foreground"
          />
          <Button
            type="submit"
            size="icon-sm"
            disabled={streaming || !draft.trim()}
            aria-label={streaming ? 'Answering' : 'Send'}
          >
            {streaming ? (
              <LoaderCircle className="animate-spin" aria-hidden="true" />
            ) : (
              <ArrowUp aria-hidden="true" />
            )}
          </Button>
        </form>
      </div>
      <div ref={endRef} />
    </main>
  )
}

function Message({ text }: { text: string }) {
  return (
    <p className="ml-auto w-fit max-w-[85%] rounded-lg bg-secondary px-3.5 py-2 text-sm leading-6 wrap-break-word">
      {text}
    </p>
  )
}

function Reply({ children }: { children: ReactNode }) {
  return (
    <div className="flex gap-3">
      <div
        className="mt-px flex size-6 shrink-0 items-center justify-center rounded-md border bg-card"
        aria-hidden="true"
      >
        <img src="/favicon.svg?v=4" alt="" className="size-3.5" width="14" height="14" />
      </div>
      <div className="min-w-0 flex-1">{children}</div>
    </div>
  )
}

function Status({ text }: { text: string }) {
  return (
    <p role="status" className="flex h-6 items-center gap-2 text-sm text-muted-foreground">
      <LoaderCircle className="size-4 animate-spin" aria-hidden="true" /> {text}
    </p>
  )
}
