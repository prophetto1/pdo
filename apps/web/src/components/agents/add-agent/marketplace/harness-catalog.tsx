// Adapted from OpenAgents launcher marketplace-grid.tsx (MIT). See third-party/openagents/harness-catalog.json.
import { useState } from 'react'
import { Check, Plus } from 'lucide-react'

import { Button } from '@/components/ui/button'
import { Card, CardContent, CardFooter, CardHeader, CardTitle } from '@/components/ui/card'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import type { HarnessChoice } from '@/lib/harness-catalog-api'

import { AgentIcon } from './agent-icon'

type Actions = {
  choose?: boolean
  project: boolean
  canManage: boolean
  saving: HarnessChoice | undefined
  onChange: (choice: HarnessChoice) => void
  onConfigure?: (choice: HarnessChoice) => void
}

export function HarnessGrid({ rows, ...actions }: Actions & { rows: HarnessChoice[] }) {
  const groups = new Map<string, HarnessChoice[]>()
  for (const row of rows) {
    const group = groups.get(row.harness_id) ?? []
    group.push(row)
    groups.set(row.harness_id, group)
  }
  return (
    <div className="@container">
      <div className="grid grid-cols-1 gap-3.5 @min-[621px]:grid-cols-2 @min-[961px]:grid-cols-3">
        {[...groups].map(([id, choices]) => <HarnessCard key={id} choices={choices} {...actions} />)}
      </div>
    </div>
  )
}

function HarnessCard({ choices, project, canManage, saving, onChange, onConfigure, choose }: Actions & { choices: HarnessChoice[] }) {
  const [provider, setProvider] = useState<string>()
  const item = choices.find(row => row.provider_key === provider) ?? choices.find(row => row.enabled) ?? choices[0]!
  const busy = saving?.harness_id === item.harness_id && saving.provider_key === item.provider_key
  const action = choose ? 'Choose' : project ? (item.enabled ? 'Remove from project' : 'Add to project')
    : (item.enabled ? 'Stop sharing' : 'Share with projects')
  const state = project ? (item.enabled ? 'In this project' : 'Available') : (item.enabled ? 'Shared' : 'Not shared')
  return (
    <Card data-testid={'harness-' + item.harness_id}
      className="min-w-0 gap-3 overflow-hidden py-0 text-sm shadow-none transition-colors hover:border-foreground/25">
      <CardHeader className="flex min-w-0 items-center gap-3 px-5 pt-4">
        <AgentIcon icon={item.icon} size={44} />
        <div className="grid min-w-0 flex-1 gap-1">
          <CardTitle className="text-base leading-snug">{item.title}</CardTitle>
          {choices.length === 1
            ? <span className="text-sm text-muted-foreground">{item.provider_label}</span>
            : <Select value={item.provider_key} onValueChange={setProvider} disabled={busy}>
              <SelectTrigger size="sm" aria-label={'Provider for ' + item.title}
                className="max-w-full border-0 p-0 text-muted-foreground shadow-none data-[size=sm]:h-5 dark:bg-transparent">
                <SelectValue>{item.provider_label}</SelectValue>
              </SelectTrigger>
              <SelectContent>
                {choices.map(row => <SelectItem key={row.provider_key} value={row.provider_key}>
                  {row.provider_label}{!choose && row.enabled ? (project ? ' · In project' : ' · Shared') : ''}
                </SelectItem>)}
              </SelectContent>
            </Select>}
        </div>
      </CardHeader>
      <CardContent className="flex-1 px-5 text-sm leading-relaxed text-muted-foreground">{item.description}</CardContent>
      <CardFooter className="mx-5 mt-auto flex-wrap justify-between gap-2 border-t px-0 py-2.5 [.border-t]:pt-2.5">
        <span className="inline-flex items-center gap-1 text-xs text-muted-foreground">
          {item.enabled && <Check aria-hidden="true" className="size-3.5" />}{state}
        </span>
        {canManage && <div className="flex flex-wrap gap-1">
          {item.enabled && onConfigure && <Button size="sm" type="button" variant="outline"
            aria-label={'Configure · ' + item.title + ' · ' + item.provider_label}
            disabled={Boolean(saving)} onClick={() => onConfigure(item)}>Configure</Button>}
          <Button size="sm" type="button" variant={choose ? 'outline' : item.enabled ? 'ghost' : 'outline'}
            aria-label={action + ' · ' + item.title + ' · ' + item.provider_label}
            disabled={Boolean(saving)} onClick={() => { setProvider(item.provider_key); onChange(item) }}>
            {!item.enabled && !busy && <Plus aria-hidden="true" />}
            {busy ? 'Saving…' : action}
          </Button>
        </div>}
      </CardFooter>
    </Card>
  )
}
