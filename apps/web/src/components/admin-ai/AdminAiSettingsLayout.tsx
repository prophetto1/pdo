import type { ReactNode } from 'react'

import { AdminHostShell } from '@/components/admin-ai/AdminHostShell'

export function AdminAiSettingsLayout({ children }: { children: ReactNode }) {
  return (
    <AdminHostShell>
      {children}
    </AdminHostShell>
  )
}
