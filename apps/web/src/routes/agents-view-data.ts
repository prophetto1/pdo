import { Bot } from 'lucide-react'
import type { LucideIcon } from 'lucide-react'

import type { AgentDefinition } from '@/lib/agent-definitions-api'

/**
 * Agents roster view registry — ported from the owner-pinned Studio Admin
 * file-manager page (grid/list toggle over one data set).
 * Reference: C:/Work/REFERENCES/4. DESIGN-SHADCN-COMPONENTS-ICONS-FONTS/
 *   next-shadcn-admin-dashboard-baseui/src/app/(main)/dashboard/file-manager/
 */

export type AgentsRosterView = 'grid' | 'list'

export function resolveRosterView(value: string | null | undefined): AgentsRosterView {
  return value === 'list' ? 'list' : 'grid'
}

/** Grid-card icon tile: role-keyed agent mark (single mark today, registry ready). */
export const agentRoleIcons: Record<string, LucideIcon> = {
  manager: Bot,
  principal: Bot,
  worker: Bot,
}

export const agentRoleLabels: Record<string, string> = {
  manager: 'Manager',
  principal: 'Principal',
  worker: 'Worker',
}

export function agentRoleLabel(role: string): string {
  return agentRoleLabels[role] ?? role
}

export function agentDisplayName(def: AgentDefinition): string {
  return def.label?.trim() || def.name
}

export function agentInitials(def: AgentDefinition): string {
  const source = agentDisplayName(def).trim()
  const parts = source.split(/\s+/).filter(Boolean)
  if (parts.length >= 2) {
    return `${parts[0]?.[0] ?? ''}${parts[1]?.[0] ?? ''}`.toUpperCase()
  }
  return (source.charAt(0) || 'A').toUpperCase()
}

export function agentUpdatedLabel(def: AgentDefinition): string {
  if (!def.updated_at) return '—'
  return new Date(def.updated_at).toLocaleDateString(undefined, {
    year: 'numeric',
    month: 'short',
    day: 'numeric',
  })
}

/** Lifecycle badge tone — published is the healthy default. */
export function agentLifecycleLabel(def: AgentDefinition): string {
  return def.lifecycle_state || 'draft'
}
