export const PROJECT_AGENTS_VIEWS = ['list', 'create-agent'] as const

export type ProjectAgentsView = (typeof PROJECT_AGENTS_VIEWS)[number]

export type ProjectAgentsRouteState =
  | { open: false }
  | {
      open: true
      view: ProjectAgentsView
    }

const viewIds = new Set<string>(PROJECT_AGENTS_VIEWS)

function isProjectAgentsView(value: string | null): value is ProjectAgentsView {
  return value !== null && viewIds.has(value)
}

export function parseProjectAgentsSearch(
  searchParams: URLSearchParams,
): ProjectAgentsRouteState {
  const view = searchParams.get('agents')
  if (!isProjectAgentsView(view)) {
    return { open: false }
  }

  return { open: true, view }
}

export function writeProjectAgentsSearch(
  searchParams: URLSearchParams,
  state: ProjectAgentsRouteState | null,
): URLSearchParams {
  const next = new URLSearchParams(searchParams)
  next.delete('agents')

  if (state?.open) {
    next.set('agents', state.view)
  }
  return next
}
