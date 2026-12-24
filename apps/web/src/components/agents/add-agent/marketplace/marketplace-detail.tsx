// Adapted from the OpenAgents launcher detail header, overview and requirements views (MIT package).
import { useEffect, useRef } from 'react'
import { ArrowLeft, ArrowRight, ExternalLink, RefreshCw } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import type { SetupPreset } from '@/lib/agent-capabilities-api'

import { AgentIcon } from './agent-icon'
import { describeEntry, isAvailable, runtimeOf, titleOf } from './entry-meta'
import { AgentStatusBadge, MarketplaceTags } from './marketplace-grid'

export function MarketplaceDetail({ entry, checking, onBack, onRecheck, onAdd, readOnly = false }: {
  entry: SetupPreset
  checking: boolean
  onBack: () => void
  onRecheck: () => void
  onAdd: () => void
  readOnly?: boolean
}) {
  const heading = useRef<HTMLHeadingElement>(null)
  useEffect(() => heading.current?.focus(), [])
  const info = entry.marketplace
  const install = entry.state === 'install_required'
  const specs = [
    ['Runtime', runtimeOf(entry)],
    ['Binary', info?.binary],
    ['Donor platforms', info?.platforms.join(' · ')],
    ['Dependencies', info?.dependencies.join(', ')],
  ]
  const setupLink = entry.id === 'codex' ? 'https://developers.openai.com/codex/cli/' : info?.homepage
  const donorCapabilities: Record<string, string> = {
    install: 'Managed installation',
    workspace: 'Workspace support',
    collaboration: 'Collaboration',
  }
  const capabilities = info?.support.map(key => donorCapabilities[key]).filter(Boolean)
  return <section aria-labelledby="marketplace-detail-title" className="mx-auto grid w-full max-w-4xl min-w-0 gap-4">
    <Button type="button" variant="ghost" className="w-fit" onClick={onBack}><ArrowLeft /> Marketplace</Button>
    <Card className="min-w-0 gap-4 shadow-none">
      <CardHeader className="flex flex-wrap items-start gap-4">
        <AgentIcon icon={info?.icon} size={64} />
        <div className="min-w-0 flex-1">
          <h2 className="text-2xl font-semibold tracking-tight" id="marketplace-detail-title" ref={heading} tabIndex={-1}>{titleOf(entry)}</h2>
          <p className="mt-2 text-sm text-muted-foreground">{describeEntry(entry)}</p>
        </div>
        <AgentStatusBadge entry={entry} />
      </CardHeader>
      <CardContent className="grid gap-4">
        <MarketplaceTags entry={entry} />
        <div className="flex flex-wrap items-center gap-2">
          {setupLink && <Button variant="outline" size="sm" asChild>
            <a href={setupLink} target="_blank" rel="noreferrer">
              {entry.id === 'codex' ? 'Official Codex install guide' : 'Provider website'}<ExternalLink />
            </a>
          </Button>}
          {isAvailable(entry) && !readOnly && <Button type="button" variant="outline" size="sm" disabled={checking} onClick={onRecheck}>
            <RefreshCw />{checking ? 'Checking…' : 'Recheck this computer'}
          </Button>}
          {isAvailable(entry) && !install && !readOnly && <Button size="sm" type="button" onClick={onAdd}>Add agent<ArrowRight /></Button>}
        </div>
        {install && <p className="text-sm text-muted-foreground">Install the CLI on this computer using its guide, then recheck to continue.</p>}
        {!isAvailable(entry) && <p className="text-sm text-muted-foreground">
          {entry.reason_code === 'project_attachment_required'
            ? 'Attach this project to the local PDO runtime to continue.'
            : entry.reason_code === 'pdo-coming-soon'
              ? 'Coming soon. PDO does not support this harness yet.'
              : 'PDO setup for this runtime is unavailable. You can review the provider and its requirements here.'}
        </p>}
      </CardContent>
    </Card>
    <Card className="gap-4 shadow-none">
      <CardHeader><CardTitle>Runtime requirements</CardTitle></CardHeader>
      <CardContent>
        <dl className="divide-y">
          {specs.filter(([, value]) => value).map(([label, value]) => <div key={label} className="grid grid-cols-[1fr_2fr] gap-3 py-2 text-sm">
            <dt className="text-muted-foreground">{label}</dt><dd className="break-words font-mono">{value}</dd>
          </div>)}
        </dl>
        {Boolean(capabilities?.length) && <div className="mt-4 grid gap-2 border-t pt-4">
          <h3 className="text-sm font-medium">OpenAgents capabilities</h3>
          <ul className="flex flex-wrap gap-x-5 gap-y-1 text-sm text-muted-foreground">
            {capabilities?.map(item => <li key={item}>{item}</li>)}
          </ul>
        </div>}
        {entry.id === 'glm' && <p className="mt-2 text-sm text-muted-foreground">Uses Z.AI Standard through a verified organization connection.</p>}
      </CardContent>
    </Card>
  </section>
}
