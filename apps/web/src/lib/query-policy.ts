/** Shared React Query cache policy for PDO web. */

import type { AgentCustomizationSection } from '@/lib/agent-customizations-route'
import type { ClientSessionScope } from '@/lib/session-scope'
import { executionOptionsKey } from './agent-execution-option-state.ts'

export type ProjectWorkspaceWatchCursor = {
  epoch: string
  generation: number
  reason?: 'connecting' | 'protocol_error' | 'reconciliation_failed' | 'watch_unavailable'
  repositoryAttachmentPublicId: string
  repositoryPublicId: string
  state: 'ready' | 'reconciling' | 'stale'
}

export const QUERY_KEYS = {
  agentExecutionOptions: executionOptionsKey,
  organization: {
    projects: (organizationPublicId: string | null | undefined) =>
      ['organization-projects', organizationPublicId ?? null] as const,
  },
  organizationAi: {
    providers: (
      organizationPublicId: string | null | undefined,
      filters: Readonly<Record<string, unknown>> = {},
    ) => ['organization-ai', organizationPublicId ?? null, 'providers', filters] as const,
    targets: (
      organizationPublicId: string | null | undefined,
      filters: Readonly<Record<string, unknown>> = {},
    ) => ['organization-ai', organizationPublicId ?? null, 'targets', filters] as const,
    connections: (
      organizationPublicId: string | null | undefined,
      filters: Readonly<Record<string, unknown>> = {},
    ) => ['organization-ai', organizationPublicId ?? null, 'connections', filters] as const,
    serviceRoles: (organizationPublicId: string | null | undefined) =>
      ['organization-ai', organizationPublicId ?? null, 'service-roles'] as const,
  },
  organizationVoice: {
    profiles: (organizationPublicId: string | null | undefined) =>
      ['organization-voice', organizationPublicId ?? null, 'profiles'] as const,
    catalog: (
      organizationPublicId: string | null | undefined,
      capability: 'stt' | 'tts',
      filters: Readonly<Record<string, unknown>> = {},
    ) => [
      'organization-voice',
      organizationPublicId ?? null,
      'catalog',
      capability,
      filters,
    ] as const,
  },
  agentDefinitions: {
    profile: (
      organizationPublicId: string | null | undefined,
      projectPublicId: string | null | undefined,
      viewerId: string | null | undefined,
      agentPublicId: string | null | undefined,
    ) => [
      'agent-definitions', organizationPublicId ?? null, projectPublicId ?? null,
      'profile', viewerId ?? null, agentPublicId ?? null,
    ] as const,
    list: (
      organizationPublicId: string | null | undefined,
      projectPublicId: string | null | undefined,
    ) => [
      'agent-definitions',
      organizationPublicId ?? null,
      projectPublicId ?? null,
    ] as const,
    runtimeBindingCandidates: (
      organizationPublicId: string | null | undefined,
      projectPublicId: string | null | undefined,
    ) => [
      'agent-runtime-binding-candidates',
      organizationPublicId ?? null,
      projectPublicId ?? null,
    ] as const,
  },
  projectCustomizations: {
    index: (
      organizationPublicId: string | null | undefined,
      projectPublicId: string | null | undefined,
    ) => [
      'project-customizations',
      organizationPublicId ?? null,
      projectPublicId ?? null,
    ] as const,
    section: (
      organizationPublicId: string | null | undefined,
      projectPublicId: string | null | undefined,
      section: AgentCustomizationSection,
    ) => [
      'project-customizations',
      organizationPublicId ?? null,
      projectPublicId ?? null,
      section,
    ] as const,
  },
  projectInitialization: (
    organizationPublicId: string | null | undefined,
    projectPublicId: string | null | undefined,
  ) => [
    'project-initialization',
    organizationPublicId ?? null,
    projectPublicId ?? null,
  ] as const,
  projectActiveContext: (
    organizationPublicId: string,
    projectPublicId: string,
    sessionHash: string,
  ) => [
    'project-active-context',
    organizationPublicId,
    projectPublicId,
    sessionHash,
  ] as const,
  workbench: {
    changes: ['workspace-changes'] as const,
    diffDocuments: ['workspace-diff-document'] as const,
    diffDocument: (contextLines: number, interHunkContext: number) =>
      ['workspace-diff-document', contextLines, interHunkContext] as const,
    tree: ['workspace-tree'] as const,
    file: (path: string) => ['workspace-file', path] as const,
    diff: (path: string) => ['workspace-diff', path] as const,
    voiceStatus: (channel: string) => ['voice-status', channel] as const,
  },
  projectWorkspace: {
    scope: (scope: ClientSessionScope) => [
      'project-workspace',
      scope.organizationPublicId,
      scope.projectPublicId,
      scope.sessionHash,
    ] as const,
    changes: (scope: ClientSessionScope) => [
      'project-workspace',
      scope.organizationPublicId,
      scope.projectPublicId,
      scope.sessionHash,
      'changes',
    ] as const,
    capabilities: (scope: ClientSessionScope) => [
      'project-workspace',
      scope.organizationPublicId,
      scope.projectPublicId,
      scope.sessionHash,
      'capabilities',
    ] as const,
    watchCursor: (scope: ClientSessionScope) => [
      'project-workspace',
      scope.organizationPublicId,
      scope.projectPublicId,
      scope.sessionHash,
      'watch-cursor',
    ] as const,
    tree: (scope: ClientSessionScope) => [
      'project-workspace',
      scope.organizationPublicId,
      scope.projectPublicId,
      scope.sessionHash,
      'tree',
    ] as const,
    file: (scope: ClientSessionScope, path: string) => [
      'project-workspace',
      scope.organizationPublicId,
      scope.projectPublicId,
      scope.sessionHash,
      'file',
      path,
    ] as const,
    diffs: (scope: ClientSessionScope, authorityKey: string) => [
      'project-workspace',
      scope.organizationPublicId,
      scope.projectPublicId,
      scope.sessionHash,
      'diff',
      authorityKey,
    ] as const,
    diff: (
      scope: ClientSessionScope,
      authorityKey: string,
      generationKey: string,
      path: string,
    ) => [
      'project-workspace',
      scope.organizationPublicId,
      scope.projectPublicId,
      scope.sessionHash,
      'diff',
      authorityKey,
      generationKey,
      path,
    ] as const,
  },
  imageDock: {
    location: (scope: ClientSessionScope) => [
      'image-dock',
      scope.organizationPublicId,
      scope.projectPublicId,
      'location',
    ] as const,
    inventory: (
      scope: ClientSessionScope,
      hostRevision: string,
      locationRevision: string,
    ) => [
      'image-dock',
      scope.organizationPublicId,
      scope.projectPublicId,
      scope.sessionHash,
      hostRevision,
      locationRevision,
      'inventory',
    ] as const,
  },
  user: {
    account: ['user', 'account'] as const,
  },
  appTheme: {
    themes: ['app-theme', 'themes'] as const,
    settings: ['app-theme', 'settings'] as const,
  },
  platformOperator: {
    access: (principalEmail: string | null | undefined) => [
      'platform-operator',
      'access',
      principalEmail?.trim().toLowerCase() || null,
    ] as const,
  },
  routines: {
    list: (organizationPublicId: string, projectPublicId: string, status?: string | null) => [
      'project-routines', organizationPublicId, projectPublicId, 'list', status ?? 'default',
    ] as const,
    detail: (organizationPublicId: string, projectPublicId: string, routineId: string) => [
      'project-routines', organizationPublicId, projectPublicId, 'detail', routineId,
    ] as const,
    runs: (organizationPublicId: string, projectPublicId: string, routineId: string) => [
      'project-routines', organizationPublicId, projectPublicId, 'runs', routineId,
    ] as const,
  },
} as const

/**
 * Tiered query policy — pick the tier that matches how often the source changes.
 *
 * Each branch carries full refetch semantics, ported from Lia's proven
 * query-defaults authority (C:/Work/lia/apps/web/src/lib/query-defaults.ts).
 * Call sites MUST spread a branch rather than inventing refetch options.
 *
 * Policy (do not regress):
 * 1. Product data is "fresh" for its branch staleTime — remounts do not
 *    refetch while fresh.
 * 2. Do not set refetchOnMount: 'always' unless the surface is a live stream
 *    with no durable cache (document the exception at the call site).
 * 3. Do not use staleTime: 0 on product list/detail queries.
 * 4. Soft auth refresh must not disable product queries — gate on
 *    isAuthenticated only, not on session refresh state.
 * 5. One resource ⇒ one query key family; split keys only for true
 *    parameter differences.
 * 6. Window-focus refetch is off for product and auth policies
 *    (cache-first shell): clicking back into the window must not re-ask
 *    "who am I / what can I access".
 * 7. Access and account reads (auth branch) are fetched once per session
 *    and invalidated explicitly on auth transitions (login, logout,
 *    session restore) — not per mount, per focus, or per reconnect.
 * 8. The server remains the per-request authorization boundary; client
 *    access checks are route presentation, never a security control.
 */
export const QUERY_POLICY = {
  default: {
    staleTime: 5 * 60 * 1000,
    gcTime: 30 * 60 * 1000,
    refetchOnMount: true,
    refetchOnReconnect: true,
    refetchOnWindowFocus: false,
    retry: 1,
  },
  /** User account / workspace scope — changes on login, not on every route. */
  profile: {
    staleTime: 5 * 60 * 1000,
    gcTime: 30 * 60 * 1000,
    refetchOnMount: false,
    refetchOnReconnect: false,
    refetchOnWindowFocus: false,
    retry: 1,
  },
  /** Session identity and access (account probe, platform-operator access). */
  auth: {
    staleTime: 5 * 60 * 1000,
    gcTime: 30 * 60 * 1000,
    refetchOnMount: false,
    refetchOnReconnect: false,
    refetchOnWindowFocus: false,
    retry: 1,
  },
  settings: {
    staleTime: 10 * 60 * 1000,
    gcTime: 30 * 60 * 1000,
    refetchOnMount: true,
    refetchOnReconnect: true,
    refetchOnWindowFocus: false,
    retry: 1,
  },
  /** Runtimes, approvals, diffs — intentionally fresh; still no focus thrash. */
  live: {
    staleTime: 0,
    gcTime: 5 * 60 * 1000,
    refetchOnMount: true,
    refetchOnReconnect: true,
    refetchOnWindowFocus: false,
    retry: 1,
  },
} as const
