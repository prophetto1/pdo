import type { ComponentPropsWithoutRef, CSSProperties, ReactNode } from 'react'

import layouts from '@/config/page-layouts.json'
import { cn } from '@/lib/cn'

export type PageLayoutId = keyof typeof layouts.pages

type PageFrameProps = Omit<ComponentPropsWithoutRef<'main'>, 'style'> & {
  pageId: PageLayoutId
  as?: 'main' | 'div' | 'section'
}

/** One owner for the outer border-box cap, responsive gutters and section rhythm. */
export function PageFrame({ pageId, as: Tag = 'main', className, ...props }: PageFrameProps) {
  const page = layouts.pages[pageId]
  const recipe = layouts.recipes[page.recipe as keyof typeof layouts.recipes]
  const dockFrame = pageId === 'project-files' && [
    'has-[[data-project-files-dock]]:content-stretch!',
    'has-[[data-project-files-dock]]:max-w-none!',
    'has-[[data-project-files-dock]]:gap-0!',
    'has-[[data-project-files-dock]]:overflow-hidden',
    'has-[[data-project-files-dock]]:p-0!',
  ]
  return (
    <Tag
      {...props}
      className={cn('pdo-page-frame', dockFrame, className)}
      data-page-frame={pageId}
      data-layout-recipe={page.recipe}
      style={{ '--page-frame-max': `var(${recipe.maxWidthToken})` } as CSSProperties}
    />
  )
}

export function PageHeader({
  title,
  description,
  actions,
  eyebrow,
}: {
  title: ReactNode
  description?: ReactNode
  actions?: ReactNode
  eyebrow?: ReactNode
}) {
  return (
    <header className="pdo-page-header" data-page-header="">
      <div className="min-w-0">
        {eyebrow ? <div className="mb-1 text-xs text-muted-foreground">{eyebrow}</div> : null}
        <h1 className="text-balance text-xl font-semibold tracking-tight text-foreground">{title}</h1>
        {description ? (
          <div className="mt-1 max-w-prose text-pretty text-sm leading-6 text-muted-foreground">
            {description}
          </div>
        ) : null}
      </div>
      {actions ? <div className="flex min-w-0 shrink-0 flex-wrap items-center gap-2">{actions}</div> : null}
    </header>
  )
}

/** Containment expresses purpose; it does not impose Card's padding or elevation. */
export function PageSection({
  treatment = 'open',
  className,
  ...props
}: ComponentPropsWithoutRef<'section'> & {
  treatment?: 'open' | 'divided' | 'contained'
}) {
  return (
    <section
      {...props}
      className={cn('pdo-page-section', className)}
      data-page-section={treatment}
    />
  )
}
