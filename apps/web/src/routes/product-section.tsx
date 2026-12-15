'use client'

import { type ReactNode } from 'react'

import { AppShell } from '@/components/layout/AppShell'
import { Sheet } from '@/components/layout/Sheet'
import { Badge } from '@/components/ui/badge'
import { ScrollArea } from '@/components/ui/scroll-area'
import { Separator } from '@/components/ui/separator'
import { typographyStyle } from '@/lib/design-system'

type ProductSectionPageProps = {
  children?: ReactNode
  description: string
  route: string
  scope: 'current user' | 'workspace' | 'workspace session'
  title: string
}

export function ProductSectionPage({
  children,
  route,
  scope,
  title,
}: ProductSectionPageProps) {
  return (
    <AppShell>
      <Sheet className="min-h-0 min-w-0 flex-1">
        <h1 className="sr-only">{title}</h1>
        <div aria-hidden="true" className="h-14 shrink-0" />
        <ScrollArea className="min-h-0 flex-1" viewportClassName="min-h-0">
          <div className="mx-auto grid w-full max-w-[calc(var(--shell-settings-content-max)+3rem)] gap-5 px-6 py-7">
            <section className="overflow-hidden rounded-[10px] border border-border bg-card">
              <div className="px-5 py-3.5">
                <p className="mb-0.5 text-muted-foreground" style={typographyStyle('ui.overline')}>
                  Route contract
                </p>
                <h2 className="text-sm font-semibold">{title}</h2>
              </div>
              <Separator className="bg-border" />
              <div className="divide-y divide-border">
                <div className="flex flex-col gap-3 px-5 py-4 sm:flex-row sm:items-center sm:justify-between">
                  <div>
                    <div style={typographyStyle('ui.body-strong')}>Scope</div>
                    <p className="mt-1 max-w-[58ch] text-muted-foreground" style={typographyStyle('ui.caption')}>
                      {scope}
                    </p>
                  </div>
                  <Badge variant="secondary">{scope}</Badge>
                </div>
                <div className="flex flex-col gap-3 px-5 py-4 sm:flex-row sm:items-center sm:justify-between">
                  <div>
                    <div style={typographyStyle('ui.body-strong')}>Browser route</div>
                    <p className="mt-1 max-w-[58ch] text-muted-foreground" style={typographyStyle('code.inline')}>
                      {route}
                    </p>
                  </div>
                </div>
              </div>
            </section>
            {children}
          </div>
        </ScrollArea>
      </Sheet>
    </AppShell>
  )
}
