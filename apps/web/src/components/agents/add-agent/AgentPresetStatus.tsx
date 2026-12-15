// Adapted from OpenAgents agent-setup-status.tsx. See third-party/openagents/add-agent-setup.json.
import { Badge } from '@/components/ui/badge'
import type { SetupPreset } from '@/lib/agent-capabilities-api'

const labels: Record<SetupPreset['state'], string> = {
  support_pending: 'Support pending',
  install_required: 'Install required',
  connect_account: 'Connect account',
  choose_model: 'Choose model',
  detected: 'Detected',
}

export function MarketStatusBadge({ state, ready = false }: { state: SetupPreset['state']; ready?: boolean }) {
  return <Badge variant={ready ? 'secondary' : 'outline'}>{ready ? 'Ready' : labels[state]}</Badge>
}
