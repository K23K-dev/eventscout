import { useQuery } from '@tanstack/react-query'
import { ArrowLeft, ArrowRight, Search, X } from 'lucide-react'
import { useRef, type FormEvent, type ReactNode } from 'react'
import { useSearchParams } from 'react-router-dom'
import { fetchEvents } from '@/lib/api'
import { DateRangePicker } from '@/components/DateRangePicker'
import { EventTile } from '@/components/EventCard'
import { TopicSelect } from '@/components/TopicSelect'
import { Button } from '@/components/ui/button'
import { cn } from '@/utils/cn'
import { dateRange, dateWindow } from '@/utils/format'

const searchInput = cn(
  'w-full min-w-0 rounded-md border border-input bg-transparent px-3 py-1 text-base shadow-xs transition-[color,box-shadow] outline-none',
  'selection:bg-primary selection:text-primary-foreground',
  'placeholder:text-muted-foreground disabled:pointer-events-none disabled:cursor-not-allowed disabled:opacity-50 md:text-sm dark:bg-input/30',
  'focus-visible:border-ring focus-visible:ring-[3px] focus-visible:ring-ring/50',
  'aria-invalid:border-destructive aria-invalid:ring-destructive/20 dark:aria-invalid:ring-destructive/40',
  'h-10 pr-10 pl-9 [&::-webkit-search-cancel-button]:hidden',
)

const filterKeys = ['q', 'date_from', 'date_to', 'region', 'price_status', 'topic', 'page']
const toggleFilters = [
  { key: 'price_status', value: 'free', label: 'Free' },
  { key: 'region', value: 'gt', label: 'Georgia Tech' },
]

export function Discover() {
  const [searchParams, setSearchParams] = useSearchParams()
  const resultsHeading = useRef<HTMLHeadingElement>(null)

  const params = new URLSearchParams()
  for (const key of filterKeys) {
    const value = searchParams.get(key)?.trim()
    if (value) params.set(key, value)
  }
  params.set('page_size', '24')

  const query = useQuery({
    queryKey: ['events', params.toString()],
    queryFn: ({ signal }) => fetchEvents(params, signal),
  })

  const { start, end } = dateWindow(params)
  const hasFilters = filterKeys.some(key => key !== 'page' && params.has(key))
  const keywords = params.get('q') || ''
  const topic = params.get('topic')

  function apply(values: Record<string, string>) {
    const next = new URLSearchParams(searchParams)
    if (values.page === undefined) next.delete('page')

    for (const [key, value] of Object.entries(values)) {
      if (value.trim()) next.set(key, value.trim())
      else next.delete(key)
    }

    setSearchParams(next)
    focusResults()
  }

  function search(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    apply({ q: String(new FormData(event.currentTarget).get('q') || '') })
  }

  function reset() {
    setSearchParams({})
    focusResults()
  }

  function focusResults() {
    resultsHeading.current?.focus({ preventScroll: true })
    resultsHeading.current?.scrollIntoView({ block: 'start', behavior: 'instant' })
  }

  const heading = query.isPending
    ? 'Finding events…'
    : query.isError
      ? 'Events unavailable'
      : `${query.data.total.toLocaleString()} ${query.data.total === 1 ? 'event' : 'events'}${keywords ? ` for “${keywords}”` : ''}`

  return (
    <main id="main" tabIndex={-1} className="w-full pb-16 focus:outline-none">
      <title>Discover events · EventScout</title>
      <header className="pt-10 pb-6 sm:pt-14">
        <h1 className="text-3xl font-semibold tracking-tight sm:text-4xl">Discover</h1>
        <p className="mt-2 text-muted-foreground">
          Talks, shows, and something different for your weekend, from calendars across Georgia Tech
          and Atlanta.
        </p>
      </header>

      <form key={keywords} className="relative" onSubmit={search} role="search">
        <Search
          className="pointer-events-none absolute top-1/2 left-3 size-4 -translate-y-1/2 text-muted-foreground"
          aria-hidden="true"
        />
        <label className="sr-only" htmlFor="search">
          Search events
        </label>
        <input
          data-slot="input"
          id="search"
          name="q"
          type="search"
          defaultValue={keywords}
          maxLength={200}
          placeholder="Search events, venues, or topics"
          className={searchInput}
        />
        {keywords && (
          <Button
            type="button"
            variant="ghost"
            size="icon-sm"
            className="absolute top-1/2 right-1 -translate-y-1/2 text-muted-foreground"
            onClick={() => apply({ q: '' })}
            aria-label="Clear search"
          >
            <X aria-hidden="true" />
          </Button>
        )}
      </form>

      <div className="mt-3 flex flex-wrap items-center gap-2">
        <DateRangePicker
          start={start}
          end={end}
          custom={params.has('date_from') || params.has('date_to')}
          apply={(from, until) => apply({ date_from: from, date_to: until })}
        />
        {toggleFilters.map(({ key, value, label }) => {
          const pressed = params.get(key) === value
          return (
            <Button
              key={key}
              type="button"
              variant="ghost"
              size="sm"
              className="min-w-8 border border-input bg-transparent shadow-xs transition-[color,box-shadow] aria-pressed:bg-accent aria-pressed:text-primary dark:hover:bg-accent"
              aria-pressed={pressed}
              onClick={() => apply({ [key]: pressed ? '' : value })}
            >
              {label}
            </Button>
          )
        })}
        <TopicSelect topic={topic} onChange={topic => apply({ topic })} />
      </div>

      <section className="mt-8" aria-labelledby="results-heading" aria-busy={query.isFetching}>
        <div className="flex items-end justify-between gap-4 border-b pb-3">
          <div>
            <h2
              id="results-heading"
              ref={resultsHeading}
              tabIndex={-1}
              className="scroll-mt-20 text-sm font-medium focus:outline-none"
              aria-live="polite"
            >
              {heading}
            </h2>
            <p className="mt-0.5 text-xs text-muted-foreground">
              {dateRange(start, end)} · Eastern time
            </p>
          </div>
          {hasFilters && (
            <Button variant="ghost" size="sm" className="text-muted-foreground" onClick={reset}>
              Clear filters
            </Button>
          )}
        </div>

        {query.isPending ? (
          <p role="status" className="mt-6 text-sm text-muted-foreground">
            Loading events…
          </p>
        ) : query.isError ? (
          <Notice title="We couldn’t load these events." text={query.error.message} role="alert">
            <Button variant="outline" size="sm" onClick={() => void query.refetch()}>
              Try again
            </Button>
          </Notice>
        ) : query.data.items.length === 0 ? (
          <Notice
            title={query.data.total > 0 ? 'No events on this page.' : 'No events found.'}
            text={
              query.data.total > 0
                ? 'The event list may have changed. Head back to the first page.'
                : 'Try another search, a wider date range, or fewer filters.'
            }
          >
            <Button
              variant="outline"
              size="sm"
              onClick={() => (query.data.total > 0 ? apply({ page: '1' }) : reset())}
            >
              {query.data.total > 0 ? 'Go to first page' : 'Show all events'}
            </Button>
          </Notice>
        ) : (
          <>
            <div className="mt-6 grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4">
              {query.data.items.map(event => (
                <EventTile key={event.id} event={event} />
              ))}
            </div>
            <nav className="mt-8 flex items-center justify-between gap-3" aria-label="Event pages">
              <Button
                variant="outline"
                size="sm"
                disabled={query.data.page <= 1}
                onClick={() => apply({ page: String(query.data.page - 1) })}
              >
                <ArrowLeft aria-hidden="true" /> Previous
              </Button>
              <span className="text-xs text-muted-foreground tabular-nums">
                Page {query.data.page} of{' '}
                {Math.ceil(query.data.total / query.data.page_size).toLocaleString()}
              </span>
              <Button
                variant="outline"
                size="sm"
                disabled={!query.data.has_more}
                onClick={() => apply({ page: String(query.data.page + 1) })}
              >
                Next <ArrowRight aria-hidden="true" />
              </Button>
            </nav>
          </>
        )}
      </section>
    </main>
  )
}

function Notice({
  title,
  text,
  role,
  children,
}: {
  title: string
  text: string
  role?: 'alert'
  children: ReactNode
}) {
  return (
    <div className="mt-6 rounded-lg border border-dashed px-6 py-14 text-center" role={role}>
      <h3 className="text-sm font-medium">{title}</h3>
      <p className="mx-auto mt-1 max-w-sm text-sm text-muted-foreground">{text}</p>
      <div className="mt-5">{children}</div>
    </div>
  )
}
