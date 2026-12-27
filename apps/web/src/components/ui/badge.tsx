import type { ComponentProps } from "react"
import { cn } from "@/utils/cn"

export function Badge({ className, ...props }: ComponentProps<"span">) {
  return (
    <span
      className={cn(
        "inline-flex w-fit shrink-0 items-center justify-center gap-1 overflow-hidden rounded-md border border-border px-1.5 py-0.5 text-xs font-medium whitespace-nowrap text-foreground transition-[color,box-shadow] [&>svg]:pointer-events-none [&>svg]:size-3",
        className
      )}
      {...props}
    />
  )
}
