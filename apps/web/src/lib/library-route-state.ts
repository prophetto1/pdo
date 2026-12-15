export type LibraryScope = Readonly<{
  organizationPublicId: string
  projectPublicId: string
}>

export type LibrarySurface = 'project-files' | 'explorer' | 'changes'

export type LibraryRouteState = {
  category: 'files' | 'artifacts' | 'all'
  surface: LibrarySurface
  view: 'cards' | 'table'
  uploadRequested: boolean
}

export function readLibraryRouteState(pathname: string, search: URLSearchParams): LibraryRouteState {
  const category = search.get('category')
  const surface = search.get('surface')
  const view = search.get('view')
  const uploadRequested = search.get('action') === 'upload' || pathname.endsWith('/library/new')
  const artifactQuery = category !== null || view !== null
  return {
    category: category === 'artifacts' || category === 'all' ? category : 'files',
    surface: uploadRequested
      ? 'project-files'
      : surface === 'project-files' || surface === 'changes'
        ? surface
        : artifactQuery
          ? 'project-files'
          : 'explorer',
    view: view === 'table' ? 'table' : 'cards',
    uploadRequested,
  }
}

/** Change only Library-owned keys. Pathname consumption belongs to the route. */
export function writeLibraryRouteState(search: URLSearchParams, next: LibraryRouteState): URLSearchParams {
  const result = new URLSearchParams(search)
  if (next.category === 'files') result.delete('category')
  else result.set('category', next.category)
  if (next.surface === 'explorer') result.delete('surface')
  else result.set('surface', next.surface)
  if (next.view === 'cards') result.delete('view')
  else result.set('view', next.view)
  if (next.uploadRequested) result.set('action', 'upload')
  else if (result.get('action') === 'upload') result.delete('action')
  return result
}
