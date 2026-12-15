import { createContext, useContext } from 'react'
import type { AiSettingsProject } from '@/hooks/use-ai-settings-project'
import type { AiSettingsOrigin } from '@/lib/admin-ai-routes'

export type AdminAiScope = {
  organizationName: string
  organizationPublicId: string
  project: AiSettingsProject
  origin: AiSettingsOrigin | null
  retryProject: () => void
  hrefFor?: (href: string) => string
}

export const AdminAiContext = createContext<AdminAiScope | null>(null)

export function useAdminAiScope(): AdminAiScope {
  const value = useContext(AdminAiContext)
  if (!value) throw new Error('AI settings require an authenticated administration scope')
  return value
}
