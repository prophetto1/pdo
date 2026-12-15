// Adapted from the OpenAgents Workspace AgentSetupWizard frame (Apache-2.0).
import { ArrowLeft, ArrowRight, Check } from 'lucide-react'
import type { ReactNode, Ref } from 'react'
import { Button } from '@/components/ui/button'
import { Separator } from '@/components/ui/separator'
import type { SetupPreset, SetupPresets } from '@/lib/agent-capabilities-api'
import { cn } from '@/lib/cn'
import { AgentIcon } from './marketplace/agent-icon'
import { titleOf } from './marketplace/entry-meta'

function hostStatus(host: SetupPresets['host']) {
  const statuses: Record<SetupPresets['host']['enrollment'], string> = {
    connected: 'Paired daemon has recent contact',
    offline: 'Paired daemon disconnected',
    stale: 'Paired daemon has no recent contact',
    waiting: 'Paired daemon has not connected yet',
    unbound: 'No separate daemon binding',
    unknown: 'Daemon status unavailable',
  }
  return statuses[host.enrollment]
}

export function AgentPresetSetupPanel({ step, preset, host, heading, headingId, onSelect, onBack, onCancel, footer, children }: {
  step: 'name' | 'account'
  preset: SetupPreset
  host: SetupPresets['host']
  heading: Ref<HTMLHeadingElement>
  headingId: string
  onSelect: () => void
  onBack: () => void
  onCancel: () => void
  footer: ReactNode
  children: ReactNode
}) {
  return (
    <section aria-labelledby={headingId} id="agent-preset-setup-panel" data-testid="agent-setup-wizard"
      className="mx-auto flex w-full max-w-2xl min-w-0 flex-col gap-6">
      <Button type="button" variant="ghost" size="sm" onClick={onSelect} className="-ml-2 self-start text-muted-foreground">
        <ArrowLeft /> Change agent
      </Button>
      <ol aria-label="Agent setup progress" className="flex flex-wrap items-center gap-3 text-sm">
        {(['name', 'account'] as const).map((item, index) => (
          <li key={item} aria-current={step === item ? 'step' : undefined}
            className={cn('flex shrink-0 items-center gap-2 whitespace-nowrap', step === item ? 'font-medium text-foreground' : 'text-muted-foreground')}>
            {index === 1 && <Separator className="mr-1 data-[orientation=horizontal]:w-5 sm:data-[orientation=horizontal]:w-8" />}
            <span aria-hidden="true" data-testid="agent-setup-step-badge" className={cn('flex size-6 shrink-0 items-center justify-center rounded-full text-xs',
              index === 0 || step === 'account' ? 'bg-foreground text-background' : 'bg-muted')}>
              {index === 0 && step === 'account' ? <Check className="size-3.5" /> : index + 1}
            </span>
            {index === 0 ? 'Name your agent' : 'Connect account'}
          </li>
        ))}
      </ol>
      <header className="flex items-center gap-4">
        <AgentIcon icon={preset.marketplace?.icon} size={48} />
        <div className="min-w-0">
          <h1 className="text-2xl font-semibold tracking-tight" id={headingId} tabIndex={-1} ref={heading}>
            {step === 'name' ? 'Name your agent' : 'Connect account'}
          </h1>
          <p className="mt-1 break-words text-sm text-muted-foreground">{titleOf(preset)} · This computer</p>
          <p className="mt-1 text-xs text-muted-foreground">
            {host.attachment === 'attached' ? 'Project folder attached' : host.attachment === 'required'
              ? 'Project folder attachment required' : 'Project folder status unavailable'}
          </p>
          <p className="text-xs text-muted-foreground">{hostStatus(host)}</p>
        </div>
      </header>
      {children}
      <footer className="sticky bottom-0 z-10 flex flex-wrap items-center justify-between gap-2 border-t bg-background py-4">
        <Button type="button" variant="ghost" onClick={onBack}><ArrowLeft /> Back</Button>
        <div className="flex flex-wrap gap-2">
          <Button type="button" variant="outline" onClick={onCancel}>Cancel</Button>
          {footer}
        </div>
      </footer>
    </section>
  )
}

export function SetupContinue({ disabled, form, onClick }: { disabled: boolean; form?: string; onClick?: () => void }) {
  return <Button type={form ? 'submit' : 'button'} form={form} disabled={disabled} onClick={onClick}>
    Continue<ArrowRight />
  </Button>
}
