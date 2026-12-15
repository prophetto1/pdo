// Adapted from OpenAgents AgentSetupWizard and ManualSignInGuide.
import { type ReactNode, type Ref } from 'react'
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { type SetupPreset, type SetupPresets } from '@/lib/agent-capabilities-api'
import { errorMessage } from '@/lib/pdo-api'
import { AgentSetupAuthChoice } from './AgentSetupAuthChoice'

export function AgentPresetSetupPanel({ host, preset, heading, children, error, pending, canContinue, onRecheck, onContinue }: {
  host: SetupPresets['host']
  preset: SetupPreset
  heading: Ref<HTMLHeadingElement>
  children: ReactNode
  error: unknown
  pending: boolean
  canContinue: boolean
  onRecheck: () => void
  onContinue: () => void
}) {
  const mode = preset.auth_modes[0]
  return (
    <Card className="gap-4 py-4" id="agent-preset-setup-panel">
      <CardHeader>
        <CardTitle><h3 ref={heading} tabIndex={-1}>{preset.title} setup</h3></CardTitle>
        <p className="text-sm text-muted-foreground">
          This computer{host.enrollment === 'connected' ? ' · Runtime connected' : host.enrollment === 'stale' ? ' · Runtime disconnected' : ''}
        </p>
      </CardHeader>
      <CardContent className="grid gap-4">
        {mode && <AgentSetupAuthChoice mode={mode} />}
        {preset.id === 'glm' && <p className="text-sm text-muted-foreground">
          GLM sends requests through Z.AI Standard. This setup has no external CLI.
        </p>}
        {children}
        {error != null && <Alert variant="destructive"><AlertTitle>Setup options unavailable</AlertTitle>
          <AlertDescription>{errorMessage(error)}</AlertDescription></Alert>}
        <div className="flex flex-wrap justify-end gap-2">
          <Button disabled={pending} type="button" variant="outline" onClick={onRecheck}>Recheck</Button>
          <Button disabled={!canContinue || pending} type="button" onClick={onContinue}>Continue</Button>
        </div>
      </CardContent>
    </Card>
  )
}
