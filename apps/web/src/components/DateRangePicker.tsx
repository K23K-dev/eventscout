import { CalendarDays, ChevronLeft, ChevronRight } from 'lucide-react'
import { Popover } from 'radix-ui'
import { useState } from 'react'
import { DayButton, DayPicker, type DateRange, type CustomComponents } from 'react-day-picker'
import { cn } from '@/utils/cn'
import { addDays, dateRange } from '@/utils/format'
import { Button, buttonVariants } from '@/components/ui/button'

const popoverContent = cn(
  'z-50 origin-(--radix-popover-content-transform-origin) rounded-md border bg-popover text-popover-foreground shadow-md outline-hidden',
  'data-[side=bottom]:slide-in-from-top-2 data-[side=left]:slide-in-from-right-2',
  'data-[side=right]:slide-in-from-left-2 data-[side=top]:slide-in-from-bottom-2',
  'data-[state=closed]:animate-out data-[state=closed]:fade-out-0 data-[state=closed]:zoom-out-95',
  'data-[state=open]:animate-in data-[state=open]:fade-in-0 data-[state=open]:zoom-in-95 w-auto p-0',
)
const navButton = cn(buttonVariants({ variant: 'ghost' }), 'size-8 p-0 select-none')
const dayButton = cn(
  buttonVariants({ variant: 'ghost', size: 'icon-sm' }),
  'flex aspect-square size-auto w-full min-w-8 flex-col gap-1 leading-none font-normal',
  'group-data-[focused=true]/day:relative group-data-[focused=true]/day:z-10 group-data-[focused=true]/day:border-ring group-data-[focused=true]/day:ring-[3px] group-data-[focused=true]/day:ring-ring/50',
  'data-[endpoint=true]:bg-primary data-[endpoint=true]:text-primary-foreground dark:hover:text-accent-foreground',
  'data-[middle=true]:rounded-none data-[middle=true]:bg-accent data-[middle=true]:text-accent-foreground',
)

const calendarComponents: Partial<CustomComponents> = {
  Chevron: ({ orientation }) =>
    orientation === 'left' ? (
      <ChevronLeft className="size-4" />
    ) : (
      <ChevronRight className="size-4" />
    ),
  DayButton: props => (
    <DayButton
      {...props}
      data-endpoint={props.modifiers.selected && !props.modifiers.range_middle}
      data-middle={props.modifiers.range_middle}
    />
  ),
}

const toDate = (day: string) => new Date(`${day}T00:00:00`)
const toDay = (date: Date) =>
  `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, '0')}-${String(date.getDate()).padStart(2, '0')}`

export function DateRangePicker({
  start,
  end,
  custom,
  apply,
}: {
  start: string
  end: string
  custom: boolean
  apply: (from: string, until: string) => void
}) {
  const [open, setOpen] = useState(false)
  const [range, setRange] = useState<DateRange | undefined>()
  const from = range?.from
  const to = range?.to ?? from
  const tooLong = !!(from && to && toDay(to) > addDays(toDay(from), 89))

  return (
    <Popover.Root
      data-slot="popover"
      open={open}
      onOpenChange={next => {
        setOpen(next)
        if (next) setRange({ from: toDate(start), to: toDate(end) })
      }}
    >
      <Popover.Trigger data-slot="popover-trigger" asChild>
        <Button variant="outline" size="sm" className={cn(custom && 'bg-accent text-primary')}>
          <CalendarDays aria-hidden="true" /> {custom ? dateRange(start, end) : 'Dates'}
        </Button>
      </Popover.Trigger>
      <Popover.Portal>
        <Popover.Content
          data-slot="popover-content"
          align="start"
          sideOffset={4}
          className={popoverContent}
        >
          <DayPicker
            mode="range"
            resetOnSelect
            showOutsideDays
            selected={range}
            onSelect={setRange}
            defaultMonth={from}
            components={calendarComponents}
            classNames={{
              root: 'w-fit p-3',
              months: 'relative flex flex-col gap-4 md:flex-row',
              month: 'flex w-full flex-col gap-4',
              nav: 'absolute inset-x-0 top-0 flex w-full items-center justify-between gap-1',
              button_previous: navButton,
              button_next: navButton,
              month_caption: 'flex h-8 w-full items-center justify-center px-8',
              caption_label: 'text-sm font-medium select-none',
              month_grid: 'w-full border-collapse',
              weekdays: 'flex',
              weekday:
                'flex-1 rounded-md text-[0.8rem] font-normal text-muted-foreground select-none',
              week: 'mt-2 flex w-full',
              day: 'group/day relative aspect-square h-full w-full p-0 text-center select-none [&:last-child[data-selected=true]_button]:rounded-r-md [&:first-child[data-selected=true]_button]:rounded-l-md',
              day_button: dayButton,
              range_start: 'rounded-l-md bg-accent',
              range_end: 'rounded-r-md bg-accent',
              range_middle: 'rounded-none',
              today:
                'rounded-md bg-accent text-accent-foreground data-[selected=true]:rounded-none',
              outside: 'text-muted-foreground aria-selected:text-muted-foreground',
            }}
          />
          <div className="flex items-center justify-between gap-3 border-t px-3 py-2.5">
            <p className={cn('text-xs', tooLong ? 'text-destructive' : 'text-muted-foreground')}>
              {tooLong ? 'Pick 90 days or fewer.' : 'One day or up to 90'}
            </p>
            <Button
              size="sm"
              disabled={!from || !to || tooLong}
              onClick={() => {
                setOpen(false)
                apply(toDay(from!), addDays(toDay(to!), 1))
              }}
            >
              Apply
            </Button>
          </div>
        </Popover.Content>
      </Popover.Portal>
    </Popover.Root>
  )
}
