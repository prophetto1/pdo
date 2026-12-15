// Adapted from OpenAgents AgentSetupAuthChoice. PDO supplies the released modes.
import { IconKey, IconTerminal2 } from '@tabler/icons-react'
import type { SetupPreset } from '@/lib/agent-capabilities-api'

const auth = {
  native_account: { label: 'Codex account', Icon: IconTerminal2 },
  organization_api: { label: 'Organization API key', Icon: IconKey },
  organization_subscription: { label: 'Organization subscription', Icon: IconKey },
}

export function AgentSetupAuthChoice({ mode }: { mode: SetupPreset['auth_modes'][number] }) {
  const { label, Icon } = auth[mode]
  return (
    <div className="flex items-center gap-3 rounded-lg border border-border bg-muted/30 px-3 py-2.5">
      <Icon aria-hidden="true" className="size-5 shrink-0 text-muted-foreground" />
      <span className="text-sm font-medium">{label}</span>
    </div>
  )
}
