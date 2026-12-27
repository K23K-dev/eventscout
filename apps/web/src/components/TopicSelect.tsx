import { Check, ChevronDown, ChevronUp } from 'lucide-react'
import { Select } from 'radix-ui'
import { cn } from '@/utils/cn'
import { topics } from '@/utils/topics'

const scrollButton = 'flex cursor-default items-center justify-center py-1'

export function TopicSelect({
  topic,
  onChange,
}: {
  topic: string | null
  onChange: (topic: string) => void
}) {
  return (
    <Select.Root
      value={topic ?? 'any'}
      onValueChange={value => onChange(value === 'any' ? '' : value)}
    >
      <Select.Trigger
        aria-label="Topic"
        className={cn(
          'flex h-8 w-fit items-center justify-between gap-2 rounded-md border border-input bg-transparent px-3 py-2 text-sm whitespace-nowrap shadow-xs transition-[color,box-shadow] outline-none focus-visible:border-ring focus-visible:ring-[3px] focus-visible:ring-ring/50 dark:bg-input/30 dark:hover:bg-input/50',
          '*:data-[slot=select-value]:line-clamp-1 *:data-[slot=select-value]:flex *:data-[slot=select-value]:items-center *:data-[slot=select-value]:gap-2 [&_svg]:pointer-events-none [&_svg]:shrink-0 [&_svg]:size-4 [&_svg]:text-muted-foreground',
          topic && 'text-primary',
        )}
      >
        <Select.Value data-slot="select-value" />
        <Select.Icon asChild>
          <ChevronDown className="size-4 opacity-50" />
        </Select.Icon>
      </Select.Trigger>
      <Select.Portal>
        <Select.Content className="relative z-50 max-h-(--radix-select-content-available-height) min-w-[8rem] origin-(--radix-select-content-transform-origin) overflow-x-hidden overflow-y-auto rounded-md border bg-popover text-popover-foreground shadow-md data-[side=bottom]:slide-in-from-top-2 data-[side=left]:slide-in-from-right-2 data-[side=right]:slide-in-from-left-2 data-[side=top]:slide-in-from-bottom-2 data-[state=closed]:animate-out data-[state=closed]:fade-out-0 data-[state=closed]:zoom-out-95 data-[state=open]:animate-in data-[state=open]:fade-in-0 data-[state=open]:zoom-in-95">
          <Select.ScrollUpButton className={scrollButton}>
            <ChevronUp className="size-4" />
          </Select.ScrollUpButton>
          <Select.Viewport className="p-1">
            <TopicItem value="any" />
            {Object.keys(topics).map(key => (
              <TopicItem key={key} value={key} />
            ))}
          </Select.Viewport>
          <Select.ScrollDownButton className={scrollButton}>
            <ChevronDown className="size-4" />
          </Select.ScrollDownButton>
        </Select.Content>
      </Select.Portal>
    </Select.Root>
  )
}

function TopicItem({ value }: { value: string }) {
  const topic = topics[value]
  return (
    <Select.Item
      value={value}
      className="relative flex w-full cursor-default items-center gap-2 rounded-sm py-1.5 pr-8 pl-2 text-sm outline-hidden select-none focus:bg-accent focus:text-accent-foreground [&_svg]:pointer-events-none [&_svg]:shrink-0 [&_svg]:size-4 [&_svg]:text-muted-foreground *:[span]:last:flex *:[span]:last:items-center *:[span]:last:gap-2"
    >
      <span className="absolute right-2 flex size-3.5 items-center justify-center">
        <Select.ItemIndicator>
          <Check className="size-4" />
        </Select.ItemIndicator>
      </span>
      <Select.ItemText>
        {topic && <topic.icon style={{ color: topic.color }} aria-hidden="true" />}
        {topic?.label ?? 'All topics'}
      </Select.ItemText>
    </Select.Item>
  )
}
