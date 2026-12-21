export type AgentsRosterView = 'grid' | 'list'

export function resolveRosterView(value: string | null | undefined): AgentsRosterView {
  return value === 'list' ? 'list' : 'grid'
}
