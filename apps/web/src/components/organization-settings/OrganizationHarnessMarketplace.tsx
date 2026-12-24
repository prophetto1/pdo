// The OpenAgents marketplace gallery (AgentPresetGallery) presented on the organization AI page.
// Shows the full OpenAgents agent catalog: harnesses PDO supports come from the live harness
// catalog (Share / Configure), the rest are listed as Coming soon.
import { useMemo, useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'

import { MarketGallery } from '@/components/agents/add-agent/AgentPresetGallery'
import { useAuth } from '@/components/auth/AuthProvider'
import { OrganizationSetupDialog } from '@/components/organization-settings/HarnessSettings'
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert'
import { Button } from '@/components/ui/button'
import catalogData from '@/lib/openagents-add-agent-catalog.json'
import type { SetupPreset, SetupPresets } from '@/lib/agent-capabilities-api'
import { harnessCatalogKey, useHarnessCatalog, type HarnessChoice } from '@/lib/harness-catalog-api'

type DonorEntry = {
  name: string
  label: string
  description: string
  vendor: string
  homepage: string
  tags: string[]
  featured: boolean
  order: number
  logo: string
  binary: string | null
  dependencies: string[]
  platforms: string[]
  support: string[]
}

const DONOR_ENTRIES = (catalogData as { entries: DonorEntry[] }).entries
const SYNTHETIC_ENTRIES: DonorEntry[] = [
  {
    name: 'grok', label: 'Grok Build CLI', description: "xAI's coding agent for the terminal", vendor: 'xAI',
    homepage: 'https://x.ai/build', tags: ['coding', 'cli'], featured: true, order: 4, logo: 'xai',
    binary: null, dependencies: ['grok-build'], platforms: [], support: [],
  },
  {
    name: 'glm', label: 'GLM', description: 'Z.AI Standard model access using a verified organization API key.',
    vendor: 'Z.AI', homepage: 'https://z.ai/', tags: ['model API', 'coding', 'z.ai'], featured: false, order: 10,
    logo: 'default', binary: null, dependencies: ['direct'], platforms: [], support: [],
  },
]
const FULL_CATALOG = [...DONOR_ENTRIES, ...SYNTHETIC_ENTRIES].sort((a, b) =>
  Number(b.featured) - Number(a.featured) || a.order - b.order || a.name.localeCompare(b.name))

// OpenAgents catalog ids -> PDO harness profiles (harness_catalog.py).
const HARNESS_PROFILE: Record<string, string> = {
  codex: 'codex',
  claude: 'claude-code',
  gemini: 'gemini',
  hermes: 'hermes',
  opencode: 'opencode',
  copilot: 'copilot',
  cursor: 'cursor',
  'qwen-code': 'qwen',
  grok: 'grok-build',
}

export function buildMarketplacePresets(items: HarnessChoice[], canManage: boolean) {
  const choices = new Map<string, HarnessChoice>()
  const byProfile = new Map<string, HarnessChoice[]>()
  for (const item of items) {
    const group = byProfile.get(item.harness_id) ?? []
    group.push(item)
    byProfile.set(item.harness_id, group)
  }
  const presets: SetupPreset[] = FULL_CATALOG.map((entry, index) => {
    const profile = HARNESS_PROFILE[entry.name]
    const group = profile ? byProfile.get(profile) : undefined
    const choice = group ? (group.find(row => row.enabled) ?? group[0]) : undefined
    if (choice) choices.set(entry.name, choice)
    const shared = Boolean(choice?.enabled)
    return {
      id: entry.name,
      title: entry.label,
      subtitle: entry.vendor || 'Open source',
      group: 'vendor',
      lifecycle: 'current',
      search_aliases: [entry.name, ...(profile ? [profile] : [])],
      provider_ids: choice ? [choice.provider_key] : [],
      auth_modes: ['native_account'],
      runtime_label: entry.dependencies[0] || entry.logo || entry.name,
      state: !choice ? 'support_pending' : shared ? 'detected' : 'connect_account',
      reason_code: !choice ? 'pdo-coming-soon' : shared ? 'pdo-shared' : 'pdo-not-shared',
      marketplace: {
        label: entry.label,
        description: entry.description,
        vendor: entry.vendor,
        homepage: entry.homepage,
        tags: entry.tags,
        featured: entry.featured,
        order: index,
        icon: entry.logo,
        binary: entry.binary,
        dependencies: entry.dependencies,
        platforms: entry.platforms,
        support: entry.support,
      },
    }
  })
  const catalog: SetupPresets = {
    version: 1,
    enabled: presets.length > 0,
    revision: 'openagents-marketplace',
    can_manage_connections: canManage,
    host: { kind: 'local_windows', enrollment: 'unknown' },
    items: presets,
  }
  return { catalog, choices }
}

export function OrganizationHarnessMarketplace({ organizationPublicId }: { organizationPublicId: string }) {
  const { account } = useAuth()
  const queryClient = useQueryClient()
  const harnessCatalog = useHarnessCatalog(organizationPublicId)
  const [configure, setConfigure] = useState<HarnessChoice>()
  const prepared = useMemo(
    () => harnessCatalog.data ? buildMarketplacePresets(harnessCatalog.data.items, harnessCatalog.data.can_manage) : null,
    [harnessCatalog.data],
  )
  if (harnessCatalog.isError) return <Alert role="alert">
    <AlertTitle>The agent marketplace could not be loaded</AlertTitle>
    <AlertDescription>Check your access or try again.</AlertDescription>
    <Button type="button" variant="outline" size="sm" onClick={() => void harnessCatalog.refetch()}>Try again</Button>
  </Alert>
  if (!harnessCatalog.data || !prepared) return <p role="status">Loading the marketplace…</p>
  const items = harnessCatalog.data.items
  const setupChoice = configure && items.find(item =>
    item.harness_id === configure.harness_id && item.provider_key === configure.provider_key)
  return <div className="grid min-w-0 gap-4" data-testid="organization-harness-marketplace">
    {!harnessCatalog.data.can_manage && <p className="text-sm text-muted-foreground">You have read-only access.</p>}
    <MarketGallery catalog={prepared.catalog} active checking={harnessCatalog.isFetching} readOnly={!harnessCatalog.data.can_manage}
      onPick={entry => {
        if (!harnessCatalog.data?.can_manage) return
        const choice = prepared.choices.get(entry.id)
        if (choice) setConfigure(choice)
      }}
      onRecheck={() => void harnessCatalog.refetch()} />
    {setupChoice && harnessCatalog.data.can_manage && <OrganizationSetupDialog organization={organizationPublicId}
      choice={setupChoice} onClose={() => setConfigure(undefined)}
      refresh={() => queryClient.invalidateQueries({ queryKey: harnessCatalogKey(organizationPublicId, account?.user.id) })} />}
  </div>
}
