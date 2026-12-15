import type { ReactNode } from 'react'

import { AdminAiSettingsNav } from '@/components/admin-ai/AdminAiSettingsNav'

export function WorkspaceAiSettingsFrame({
  children,
  context,
  hrefFor,
  returnAction,
  section,
}: {
  children: ReactNode
  context: string
  hrefFor?: (href: string) => string
  returnAction: ReactNode
  section: string
}) {
  return (
    <section
      aria-labelledby="workspace-ai-settings-title"
      className="flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden bg-background"
      data-admin-ai-settings-shell=""
      data-workspace-settings=""
    >
      <header className="flex shrink-0 flex-wrap items-center gap-x-4 gap-y-1 border-b border-border px-3 py-2 sm:px-4">
        {returnAction}
        <div className="min-w-0">
          <h2 id="workspace-ai-settings-title" className="text-sm font-semibold">Workspace settings</h2>
          <p className="truncate text-xs text-muted-foreground">{context}</p>
        </div>
      </header>
      {hrefFor && <AdminAiSettingsNav section={section} hrefFor={hrefFor} />}
      <div className="flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden">{children}</div>
    </section>
  )
}
