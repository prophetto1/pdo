import { useQuery } from '@tanstack/react-query'
import { useState } from 'react'
import { FilePreview } from '@/components/library/project-files/file-preview'
import { getFileIcon } from '@/components/library/project-files/file-icons'
import { Button } from '@/components/ui/button'
import { createLibraryAssetDownloadUrl, listLibraryAssets, type LibraryAsset } from '@/lib/library-api'
import { QUERY_POLICY } from '@/lib/query-policy'

export function ThreadWorkFiles({ organizationPublicId, projectPublicId, assetId, onSelect }: {
  organizationPublicId: string
  projectPublicId: string
  assetId: string | null
  onSelect: (id: string | null) => void
}) {
  const [downloadError, setDownloadError] = useState('')
  const query = useQuery({
    queryKey: ['library', 'assets', organizationPublicId, projectPublicId, 'all'],
    queryFn: () => listLibraryAssets(organizationPublicId, projectPublicId),
    ...QUERY_POLICY.live,
  })
  const assets = query.data?.items ?? []
  const asset = assets.find((item) => item.id === assetId)

  async function download(item: LibraryAsset) {
    setDownloadError('')
    try {
      const result = await createLibraryAssetDownloadUrl(organizationPublicId, projectPublicId, item.id)
      const anchor = document.createElement('a')
      anchor.href = result.download_url
      anchor.download = result.filename
      anchor.rel = 'noreferrer'
      anchor.click()
    } catch {
      setDownloadError('The file could not be downloaded.')
    }
  }

  if (query.isError) return (
    <div className="space-y-2 p-3 text-sm">
      <p role="alert">Project files could not be loaded.</p>
      <Button size="sm" type="button" variant="outline" onClick={() => void query.refetch()}>Retry</Button>
    </div>
  )
  if (query.isPending) return <p className="p-3 text-sm" role="status">Loading project files…</p>
  if (asset) return (
    <div className="flex h-full min-h-0 flex-col overflow-auto">
      {downloadError && <p className="px-3 py-1 text-sm" role="alert">{downloadError}</p>}
      <FilePreview
        asset={asset}
        scope={{ organizationPublicId, projectPublicId }}
        onBack={() => onSelect(null)}
        onDownload={(item) => void download(item)}
      />
    </div>
  )
  return (
    <div className="min-h-0 flex-1 overflow-auto px-2 py-1 text-sm">
      {assetId && <p className="px-2 py-1 text-muted-foreground" role="status">That file is unavailable in this project.</p>}
      {assets.length === 0 && <p className="px-2 py-1 text-muted-foreground">No project files yet.</p>}
      <ul aria-label="Project files">
        {assets.map((item) => (
          <li key={item.id}>
            <Button className="h-8 w-full justify-start gap-2 px-2 text-left" title={item.filename}
              type="button" variant="ghost" onClick={() => onSelect(item.id)}>
              {getFileIcon(item.mime_type, item.filename)}
              <span className="min-w-0 truncate">{item.filename}</span>
            </Button>
          </li>
        ))}
      </ul>
    </div>
  )
}
