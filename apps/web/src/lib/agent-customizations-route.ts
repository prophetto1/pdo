export const AGENT_CUSTOMIZATION_SECTIONS = [
  'overview',
  'agents',
  'skills',
  'instructions',
  'memory',
  'hooks',
  'mcp',
  'plugins',
  'tools',
  'harness',
] as const

export type AgentCustomizationSection = (typeof AGENT_CUSTOMIZATION_SECTIONS)[number]

/** Project customization sections in their canonical sidebar order. */
export const PROJECT_CUSTOMIZATION_SECTIONS = [
  'overview',
  'agents',
  'skills',
  'instructions',
  'memory',
  'hooks',
  'mcp',
  'plugins',
  'tools',
  'harness',
] as const satisfies readonly AgentCustomizationSection[]

export type ProjectCustomizationSection = (typeof PROJECT_CUSTOMIZATION_SECTIONS)[number]

export const DEFAULT_PROJECT_CUSTOMIZATION_SECTION: ProjectCustomizationSection = 'overview'

export type AgentCustomizationsRouteState =
  | { open: false }
  | {
      open: true
      section: ProjectCustomizationSection
    }

const sectionIds = new Set<string>(PROJECT_CUSTOMIZATION_SECTIONS)

function isProjectCustomizationSection(value: string | null): value is ProjectCustomizationSection {
  return value !== null && sectionIds.has(value)
}

export function parseAgentCustomizationsSearch(
  searchParams: URLSearchParams,
): AgentCustomizationsRouteState {
  const section = searchParams.get('customizations')
  if (!isProjectCustomizationSection(section)) {
    return { open: false }
  }

  return {
    open: true,
    section,
  }
}

export function writeAgentCustomizationsSearch(
  searchParams: URLSearchParams,
  state: AgentCustomizationsRouteState | null,
): URLSearchParams {
  const next = new URLSearchParams(searchParams)
  next.delete('customizations')
  next.delete('customizationView')

  if (!state || !state.open) {
    return next
  }

  next.set('customizations', state.section)
  return next
}

export function resolveAgentCustomizationSection(
  value: string | null | undefined,
): ProjectCustomizationSection {
  return isProjectCustomizationSection(value ?? null)
    ? (value as ProjectCustomizationSection)
    : DEFAULT_PROJECT_CUSTOMIZATION_SECTION
}
