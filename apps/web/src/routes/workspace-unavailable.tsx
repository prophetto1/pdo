'use client'

import { useParams } from 'react-router'

import { AppShell } from '@/components/layout/AppShell'
import { PageFrame, PageHeader } from '@/components/layout/PageLayout'
import {
  InformationPanel,
  InformationRow,
} from '@/components/layout/InformationPanel'
import { Sheet } from '@/components/layout/Sheet'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { ScrollArea } from '@/components/ui/scroll-area'

function scopedValue(value: string | undefined) {
  return value?.trim() || null
}

export function ProjectRepositoriesPage() {
  const { organizationPublicId, projectPublicId } = useParams()
  const organizationId = scopedValue(organizationPublicId)
  const projectId = scopedValue(projectPublicId)

  return (
    <AppShell stageVariant="workbench-columns">
      <Sheet className="min-h-0 min-w-0 flex-1">
        <ScrollArea className="min-h-0 flex-1" viewportClassName="min-h-0">
          <PageFrame pageId="repositories">
            <PageHeader title="Project repositories" description="Availability and scope of repository management for this project." />
            <InformationPanel title="Repository management unavailable">
              <InformationRow
                description="Open Repository belongs to the selected project because repository access and future session creation must be authorized through organization and project membership."
                descriptionClassName="max-w-[62ch]"
                label="Scope"
              >
                <Badge variant="secondary">project</Badge>
              </InformationRow>
              <InformationRow
                description="The current API slice lists cloud repositories by provider. Project-owned repository management tables and provider connection state are not implemented behind this route."
                descriptionClassName="max-w-[62ch]"
                label="Data plane"
              >
                <Badge variant="outline">/api/git/*</Badge>
              </InformationRow>
              <InformationRow
                description="This route does not create repository rows, provider links, or launch state until those backend contracts exist."
                descriptionClassName="max-w-[62ch]"
                label="Implementation state"
              >
                <Button disabled size="sm" type="button" variant="secondary">
                  Unavailable
                </Button>
              </InformationRow>
            </InformationPanel>
            <InformationPanel title="Route identifiers">
              <InformationRow
                description="Public organization identifier. Auth and membership checks resolve the internal organization; user ids do not appear in this URL."
                descriptionClassName="max-w-[62ch]"
                label="organization_public_id"
              >
                <Badge className="font-mono" variant="outline">{organizationId ?? 'missing'}</Badge>
              </InformationRow>
              <InformationRow
                description="Public project identifier. Repository selections become project-owned data once implemented."
                descriptionClassName="max-w-[62ch]"
                label="project_public_id"
              >
                <Badge className="font-mono" variant="outline">{projectId ?? 'missing'}</Badge>
              </InformationRow>
            </InformationPanel>
          </PageFrame>
        </ScrollArea>
      </Sheet>
    </AppShell>
  )
}
