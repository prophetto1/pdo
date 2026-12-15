import { AudioLines, Mic2, Volume2 } from 'lucide-react'

import { Alert, AlertDescription } from '@/components/ui/alert'
import { Badge } from '@/components/ui/badge'
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from '@/components/ui/card'
import {
  Empty,
  EmptyDescription,
  EmptyHeader,
  EmptyTitle,
} from '@/components/ui/empty'
import {
  Item,
  ItemActions,
  ItemContent,
  ItemDescription,
  ItemGroup,
  ItemTitle,
} from '@/components/ui/item'
import { Skeleton } from '@/components/ui/skeleton'
import { useVoiceCatalog } from '@/hooks/use-organization-voice'
import type { VoiceCatalogTarget } from '@/lib/organization-voice-api'

const DISPOSITION_LABELS: Record<string, string> = {
  addon_not_provider: 'Add-on, not a provider',
  community_review_required: 'Community review required',
  deprecated: 'Deprecated upstream',
  factory_mapped: 'Static mapping reviewed',
  not_live_compatible: 'Not live compatible',
  rejected: 'Not adopted',
  upstream_unreleased: 'Upstream unreleased',
}

function targetName(item: VoiceCatalogTarget) {
  const descriptorName = item.descriptor.name
  if (typeof descriptorName === 'string' && descriptorName.trim()) return descriptorName
  const inventoryName = item.descriptor.inventory?.display_name
  if (inventoryName) return inventoryName
  return item.target?.voice_id || item.target?.model_id || item.target?.service_id || item.identity_id || 'Unknown identity'
}

function targetMetadata(item: VoiceCatalogTarget) {
  if (item.target) {
    return `${item.target.provider_id} · ${item.target.model_id || item.target.service_id}`
  }
  const inventory = item.descriptor.inventory
  const disposition = DISPOSITION_LABELS[item.integration_disposition ?? ''] ?? 'Inventory only'
  return inventory?.maintainer ? `${inventory.maintainer} · ${disposition}` : disposition
}

function ReadinessStages({ item }: { item: VoiceCatalogTarget }) {
  const stages = [
    ['Cataloged', item.cataloged],
    ['Mapped', Boolean(item.factory_mapped)],
    ['Packaged', item.packaged],
    ['Connected', item.connected],
    ['Runtime', item.runtime_verified],
    ['Voice', item.voice_verified],
  ] as const

  return (
    <div aria-label="Capability readiness" className="mt-2 flex flex-wrap gap-1">
      {stages.map(([label, active]) => (
        <Badge
          className="h-5 px-1.5 text-[10px]"
          data-active={active ? 'true' : 'false'}
          key={label}
          variant={active ? 'secondary' : 'outline'}
        >
          {label}
        </Badge>
      ))}
    </div>
  )
}

function CatalogColumn({
  capability,
  organizationPublicId,
}: {
  capability: 'stt' | 'tts'
  organizationPublicId: string
}) {
  const query = useVoiceCatalog(organizationPublicId, capability, { showUnavailable: true })
  const Icon = capability === 'stt' ? Mic2 : Volume2
  const label = capability === 'stt' ? 'Transcription' : 'Synthesis'

  return (
    <Card className="min-w-0 gap-0 py-0">
      <CardHeader className="grid-cols-[1fr_auto] border-b py-4">
        <div className="flex min-w-0 items-center gap-2">
          <Icon aria-hidden="true" className="size-4 text-muted-foreground" />
          <div className="min-w-0">
            <CardTitle className="text-sm">{label}</CardTitle>
            <CardDescription className="text-xs">Read-only catalog projection</CardDescription>
          </div>
        </div>
        <Badge variant="secondary">{query.data?.items.length ?? 0}</Badge>
      </CardHeader>
      <CardContent className="p-3">
        {query.isLoading ? (
          <div className="grid gap-2">
            <Skeleton className="h-14 w-full rounded-lg" />
            <Skeleton className="h-14 w-full rounded-lg" />
          </div>
        ) : query.isError ? (
          <Alert variant="destructive">
            <AlertDescription>This catalog projection is unavailable.</AlertDescription>
          </Alert>
        ) : query.data?.items.length ? (
          <ItemGroup className="gap-1">
            {query.data.items.map((item) => (
              <Item
                data-voice-catalog-selectable={item.selectable ? 'true' : 'false'}
                key={item.target_fingerprint}
                size="sm"
                variant="outline"
              >
                <ItemContent className="min-w-0">
                  <ItemTitle className="max-w-full truncate">{targetName(item)}</ItemTitle>
                  <ItemDescription className="truncate text-xs">
                    {targetMetadata(item)}
                  </ItemDescription>
                  <ReadinessStages item={item} />
                </ItemContent>
                <ItemActions>
                  <Badge variant={item.selectable ? 'secondary' : 'outline'}>
                    {item.selectable ? 'Ready' : item.target ? 'Unavailable' : 'Inventory only'}
                  </Badge>
                </ItemActions>
              </Item>
            ))}
          </ItemGroup>
        ) : (
          <Empty className="min-h-32 border border-dashed p-4">
            <EmptyHeader>
              <EmptyTitle className="text-sm">No {label.toLowerCase()} targets</EmptyTitle>
              <EmptyDescription>No targets are cataloged for this capability.</EmptyDescription>
            </EmptyHeader>
          </Empty>
        )}
      </CardContent>
    </Card>
  )
}

export function VoiceCatalog({ organizationPublicId }: { organizationPublicId: string }) {
  return (
    <section aria-labelledby="voice-catalog-title" className="grid gap-4">
      <div className="flex items-center gap-2">
        <AudioLines aria-hidden="true" className="size-4 text-muted-foreground" />
        <div>
          <h2 className="text-sm font-semibold" id="voice-catalog-title">Voice catalog</h2>
          <p className="text-xs leading-5 text-muted-foreground">
            Packaged speech capabilities and readiness. Assignment remains in Service Roles.
          </p>
        </div>
      </div>
      <div className="grid gap-4 lg:grid-cols-2">
        <CatalogColumn capability="stt" organizationPublicId={organizationPublicId} />
        <CatalogColumn capability="tts" organizationPublicId={organizationPublicId} />
      </div>
    </section>
  )
}
