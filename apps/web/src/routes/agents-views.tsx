import { MoreVertical } from 'lucide-react'
import { Link } from 'react-router'

import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Card, CardAction, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { DropdownMenu, DropdownMenuContent, DropdownMenuGroup, DropdownMenuItem, DropdownMenuSeparator, DropdownMenuTrigger } from '@/components/ui/dropdown-menu'
import { projectAgentDetailRoute } from '@/lib/app-routes'
import type { AgentDefinition } from '@/lib/agent-definitions-api'

import {
  agentDisplayName,
  agentInitials,
  agentLifecycleLabel,
  agentRoleLabel,
  agentUpdatedLabel,
} from './agents-view-data'

/**
 * Grid view — ported from the owner-pinned Studio Admin file-manager
 * grid (Card + muted icon tile + CardAction actions dropdown).
 */

type AgentsGridViewProps = {
  agents: AgentDefinition[]
  organizationPublicId: string
  projectPublicId: string
}

export function AgentsGridView({
  agents,
  organizationPublicId,
  projectPublicId,
}: AgentsGridViewProps) {
  return (
    <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
      {agents.map((def) => {
        const detailRoute = projectAgentDetailRoute({
          organizationPublicId,
          projectPublicId,
          agentPublicId: def.public_id,
        })
        return (
          <Card key={def.public_id} className="group/agent gap-3 p-0">
            <CardContent className="p-0">
              <div className="relative flex h-36 items-center justify-center rounded-t-lg bg-muted/50">
                <span
                  aria-hidden="true"
                  className="flex size-12 items-center justify-center rounded-lg bg-primary/10 text-base font-semibold text-primary"
                >
                  {agentInitials(def)}
                </span>
                <div className="absolute inset-x-3 bottom-3 flex items-center justify-between gap-3 text-muted-foreground text-xs">
                  <span>{agentRoleLabel(def.role)}</span>
                  <span>{agentLifecycleLabel(def)}</span>
                </div>
              </div>
            </CardContent>
            <CardHeader className="px-4 pb-4">
              <CardTitle className="truncate">{agentDisplayName(def)}</CardTitle>
              <CardDescription className="truncate">
                {def.provider}
                {def.model ? ` · ${def.model}` : ''}
              </CardDescription>
              <CardAction>
                <AgentRowActions
                  agent={def}
                  detailRoute={detailRoute}
                />
              </CardAction>
            </CardHeader>
          </Card>
        )
      })}
    </div>
  )
}

type AgentsListViewProps = {
  agents: AgentDefinition[]
  organizationPublicId: string
  projectPublicId: string
}

export function AgentsListView({
  agents,
  organizationPublicId,
  projectPublicId,
}: AgentsListViewProps) {
  return (
    <div className="overflow-hidden rounded-lg border border-border">
      <table className="w-full caption-bottom text-sm">
        <thead className="[&_tr]:border-b">
          <tr className="border-b transition-colors hover:bg-muted/50">
            <th className="h-10 px-4 text-left align-middle font-medium text-muted-foreground">Name</th>
            <th className="hidden h-10 px-4 text-left align-middle font-medium text-muted-foreground md:table-cell">Provider</th>
            <th className="hidden h-10 px-4 text-left align-middle font-medium text-muted-foreground lg:table-cell">Model</th>
            <th className="hidden h-10 px-4 text-left align-middle font-medium text-muted-foreground sm:table-cell">Updated</th>
            <th className="h-10 px-4 text-right align-middle font-medium text-muted-foreground">
              <span className="sr-only">Actions</span>
            </th>
          </tr>
        </thead>
        <tbody className="[&_tr:last-child]:border-0">
          {agents.map((def) => {
            const detailRoute = projectAgentDetailRoute({
              organizationPublicId,
              projectPublicId,
              agentPublicId: def.public_id,
            })
            return (
              <tr key={def.public_id} className="border-b transition-colors hover:bg-muted/50">
                <td className="px-4 py-2.5 align-middle">
                  <div className="flex min-w-0 items-center gap-3">
                    <span
                      aria-hidden="true"
                      className="flex size-5 items-center justify-center rounded bg-primary/10 text-[10px] font-semibold text-primary"
                    >
                      {agentInitials(def)}
                    </span>
                    <Button
                      asChild
                      className="h-auto max-w-72 justify-start px-0"
                      size="sm"
                      variant="link"
                    >
                      <Link to={detailRoute}>
                        <span className="truncate">{agentDisplayName(def)}</span>
                      </Link>
                    </Button>
                    <Badge className="hidden xl:inline-flex" variant="outline">
                      {agentRoleLabel(def.role)}
                    </Badge>
                  </div>
                </td>
                <td className="hidden px-4 py-2.5 align-middle md:table-cell">{def.provider}</td>
                <td className="hidden px-4 py-2.5 align-middle text-muted-foreground lg:table-cell">
                  {def.model || '—'}
                </td>
                <td className="hidden px-4 py-2.5 align-middle text-muted-foreground sm:table-cell">
                  {agentUpdatedLabel(def)}
                </td>
                <td className="px-4 py-2.5 text-right align-middle">
                  <div className="flex items-center justify-end">
                    <AgentRowActions agent={def} detailRoute={detailRoute} />
                  </div>
                </td>
              </tr>
            )
          })}
        </tbody>
      </table>
    </div>
  )
}

type AgentRowActionsProps = {
  agent: AgentDefinition
  detailRoute: string
}

function AgentRowActions({ agent, detailRoute }: AgentRowActionsProps) {
  return (
    <DropdownMenu>
      <DropdownMenuTrigger
        render={
          <Button
            aria-label={`Actions for ${agentDisplayName(agent)}`}
            size="icon-sm"
            variant="ghost"
          />
        }
      >
        <MoreVertical />
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end" className="w-48">
        <DropdownMenuGroup>
          <DropdownMenuItem render={<Link to={detailRoute} />}>
            Open agent
          </DropdownMenuItem>
        </DropdownMenuGroup>
        <DropdownMenuSeparator />
        <DropdownMenuGroup>
          <Badge className="mx-2 my-1" variant="secondary">
            {agentLifecycleLabel(agent)}
          </Badge>
        </DropdownMenuGroup>
      </DropdownMenuContent>
    </DropdownMenu>
  )
}
