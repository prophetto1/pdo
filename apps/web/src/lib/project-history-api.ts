import { PdoApiError, pdoFetch } from '@/lib/pdo-api'

export type ProjectHistoryScope = {
  organizationPublicId: string
  projectPublicId: string
  sessionHash: string
}

export type ProjectHistoryImportReport = {
  ok?: boolean
  error?: string
  channels?: { created?: unknown[] }
}

function scopedPath(path: '/api/export' | '/api/import', scope: ProjectHistoryScope): string {
  const query = new URLSearchParams({
    organization_public_id: scope.organizationPublicId,
    project_public_id: scope.projectPublicId,
    session_hash: scope.sessionHash,
  })
  return `${path}?${query.toString()}`
}

function responseError(
  response: Response,
  payload: ProjectHistoryImportReport | null,
  action: 'export' | 'import',
): PdoApiError {
  return new PdoApiError(
    payload?.error || `${action} failed (${response.status})`,
    response.status,
  )
}

export async function exportProjectHistory(
  scope: ProjectHistoryScope,
): Promise<{ blob: Blob; filename: string }> {
  const response = await pdoFetch(scopedPath('/api/export', scope))
  if (!response.ok) {
    const payload = (await response.json().catch(() => null)) as ProjectHistoryImportReport | null
    throw responseError(response, payload, 'export')
  }

  const disposition = response.headers.get('Content-Disposition') || ''
  const match = disposition.match(/filename="?([^";]+)"?/i)
  return {
    blob: await response.blob(),
    filename: match?.[1] || 'pdo-export.zip',
  }
}

export async function importProjectHistory(
  scope: ProjectHistoryScope,
  file: File,
): Promise<ProjectHistoryImportReport> {
  const form = new FormData()
  form.append('file', file)
  const response = await pdoFetch(scopedPath('/api/import', scope), {
    method: 'POST',
    body: form,
  })
  const report = (await response.json().catch(() => ({}))) as ProjectHistoryImportReport
  if (!response.ok || report.ok === false) {
    throw responseError(response, report, 'import')
  }
  return report
}
