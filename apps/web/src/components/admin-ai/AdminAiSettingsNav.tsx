import { Link } from 'react-router'

import { ADMIN_AI_NAV_SECTIONS, currentAdminAiSection } from '@/lib/admin-ai-routes'
import { cn } from '@/lib/cn'

export function AdminAiSettingsNav({
  section,
  hrefFor,
}: {
  section: string
  hrefFor: (href: string) => string
}) {
  const active = currentAdminAiSection(section)

  return (
    <nav
      aria-label="Workspace settings sections"
      className="flex shrink-0 items-center gap-1 overflow-x-auto border-b border-border px-3 py-1 sm:px-4"
      data-admin-ai-settings-nav=""
    >
      {ADMIN_AI_NAV_SECTIONS.map(({ href, id, label }) => (
        <Link
          key={id}
          aria-current={active?.id === id ? 'page' : undefined}
          data-ai-settings-section={id}
          to={hrefFor(href)}
          className={cn(
            'shrink-0 whitespace-nowrap rounded-md px-3 py-2 text-sm text-muted-foreground outline-none hover:bg-muted hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring',
            active?.id === id && 'bg-muted font-medium text-foreground',
          )}
        >
          {label}
        </Link>
      ))}
    </nav>
  )
}
