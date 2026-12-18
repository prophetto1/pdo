import { useRef, type KeyboardEvent } from 'react'

import { cn } from '@/lib/cn'

export type SidebarScope = 'organization' | 'project'

const SCOPES: ReadonlyArray<{ label: string; value: SidebarScope }> = [
  { label: 'Organization', value: 'organization' },
  { label: 'Project', value: 'project' },
]

/**
 * Presentation-only menu scope tabs. Selecting a tab keeps the current URL, room,
 * draft and open Work Dock mounted; only the selected sidebar menu changes.
 */
export function SidebarScopeTabs({
  className,
  onValueChange,
  value,
}: {
  className?: string
  onValueChange: (scope: SidebarScope) => void
  value: SidebarScope
}) {
  const tabsRef = useRef<Record<SidebarScope, HTMLButtonElement | null>>({
    organization: null,
    project: null,
  })

  function handleKeyDown(event: KeyboardEvent<HTMLDivElement>) {
    const currentIndex = SCOPES.findIndex((scope) => scope.value === value)
    let nextIndex: number | null = null
    if (event.key === 'ArrowRight' || event.key === 'ArrowDown') {
      nextIndex = (currentIndex + 1) % SCOPES.length
    } else if (event.key === 'ArrowLeft' || event.key === 'ArrowUp') {
      nextIndex = (currentIndex - 1 + SCOPES.length) % SCOPES.length
    } else if (event.key === 'Home') {
      nextIndex = 0
    } else if (event.key === 'End') {
      nextIndex = SCOPES.length - 1
    }
    if (nextIndex === null) return
    event.preventDefault()
    event.stopPropagation()
    const nextScope = SCOPES[nextIndex]
    if (!nextScope) return
    onValueChange(nextScope.value)
    tabsRef.current[nextScope.value]?.focus()
  }

  return (
    <div
      aria-label="Navigation scope"
      className={cn(
        'grid h-8 w-full grid-cols-2 gap-0.5 rounded-lg bg-muted/60 p-0.5 ring-1 ring-border ring-inset',
        className,
      )}
      data-sidebar-scope-tabs=""
      onKeyDown={handleKeyDown}
      role="tablist"
    >
      {SCOPES.map((scope) => {
        const active = scope.value === value
        return (
          <button
            aria-selected={active}
            className={cn(
              'inline-flex h-7 min-w-0 items-center justify-center rounded-md px-2 text-xs font-medium leading-none text-muted-foreground outline-none transition-colors hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring',
              active && 'bg-background text-foreground shadow-sm',
            )}
            data-active={active}
            data-sidebar-scope-tab={scope.value}
            key={scope.value}
            onClick={() => onValueChange(scope.value)}
            ref={(node) => { tabsRef.current[scope.value] = node }}
            role="tab"
            tabIndex={active ? 0 : -1}
            type="button"
          >
            {scope.label}
          </button>
        )
      })}
    </div>
  )
}
