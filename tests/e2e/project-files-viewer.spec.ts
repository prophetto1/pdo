import { expect, test, type Page } from '@playwright/test'
import { createHash } from 'node:crypto'
import { mkdirSync, readFileSync, writeFileSync } from 'node:fs'
import path from 'node:path'
import {
  installProjectPagesFixture,
  organization,
} from './support/project-pages-fixture'

const evidence = process.env.PDO_PROJECT_PAGES_RUN_DIR!
const images = path.join(evidence, 'images')
const fixturesDir = path.join(process.cwd(), 'tests/e2e/fixtures/project-files')
const projectFilesRoute = `/o/${organization}/p/project_a/project-files`

// Playwright's opt-out script reads navigator.serviceWorker in every frame.
// Skip that script so the deliberately opaque DOCX frame can stay sandboxed.
test.use({ serviceWorkers: 'allow' })
test.beforeAll(() => mkdirSync(images, { recursive: true }))

type FixtureId =
  | 'gfm'
  | 'docx'
  | 'pdf'
  | 'csv'
  | 'png'
  | 'bin'
  | 'oversize'
  | 'lines'
  | 'wide'

const fixtureShape: Array<{
  id: FixtureId
  assetId: string
  filename: string
  file: string
  mimeType: string
  responseType: string
  disposition: 'inline' | 'attachment'
}> = [
  { id: 'gfm', assetId: 'asset_gfm', filename: 'gfm.md', file: 'gfm.md', mimeType: 'text/markdown', responseType: 'text/markdown', disposition: 'attachment' },
  { id: 'docx', assetId: 'asset_docx', filename: 'table.docx', file: 'table.docx', mimeType: 'application/vnd.openxmlformats-officedocument.wordprocessingml.document', responseType: 'application/vnd.openxmlformats-officedocument.wordprocessingml.document', disposition: 'attachment' },
  { id: 'pdf', assetId: 'asset_pdf', filename: 'sample.pdf', file: 'sample.pdf', mimeType: 'application/pdf', responseType: 'application/pdf', disposition: 'attachment' },
  { id: 'csv', assetId: 'asset_csv', filename: 'data.csv', file: 'data.csv', mimeType: 'text/csv', responseType: 'text/csv', disposition: 'attachment' },
  { id: 'png', assetId: 'asset_png', filename: 'pixel.png', file: 'pixel.png', mimeType: 'image/png', responseType: 'image/png', disposition: 'inline' },
  { id: 'bin', assetId: 'asset_bin', filename: 'unsupported.bin', file: 'unsupported.bin', mimeType: 'application/octet-stream', responseType: 'application/octet-stream', disposition: 'attachment' },
  { id: 'oversize', assetId: 'asset_oversize', filename: 'oversize.txt', file: 'oversize.txt', mimeType: 'text/plain', responseType: 'text/plain', disposition: 'attachment' },
  { id: 'lines', assetId: 'asset_lines', filename: 'many-lines.txt', file: 'many-lines.txt', mimeType: 'text/plain', responseType: 'text/plain', disposition: 'attachment' },
  { id: 'wide', assetId: 'asset_wide', filename: 'wide.csv', file: 'wide.csv', mimeType: 'text/csv', responseType: 'text/csv', disposition: 'attachment' },
]

const fixtureBytes = new Map<FixtureId, Buffer>(
  fixtureShape.map((shape) => [shape.id, readFileSync(path.join(fixturesDir, shape.file))]),
)

function sourceManifest() {
  return fixtureShape.map((shape) => {
    const bytes = fixtureBytes.get(shape.id)!
    return {
      id: shape.id,
      asset_id: shape.assetId,
      filename: shape.filename,
      bytes: bytes.byteLength,
      sha256: createHash('sha256').update(bytes).digest('hex'),
    }
  })
}

async function installFilesRoutes(page: Page, extraFiles = 0) {
  const libraryRoot = `/api/o/${organization}/projects/project_a/library`
  const assets = fixtureShape.map((shape) => {
    const bytes = fixtureBytes.get(shape.id)!
    return {
      id: shape.assetId,
      organization_public_id: organization,
      filename: shape.filename,
      mime_type: shape.mimeType,
      byte_size: bytes.byteLength,
      project_id: 'project_a',
      source_type: 'manual',
      source_chat_session_hash: null,
      source_chat_session_title: null,
      source_artifact_id: null,
      checksum_sha256: null,
      status: 'ready',
      created_at: '2026-12-16T09:00:00Z',
      updated_at: '2026-12-16T09:00:00Z',
    }
  })
  for (let index = 1; index <= extraFiles; index += 1) {
    const id = String(index).padStart(2, '0')
    assets.push({ ...assets[0], id: 'asset_extra_' + id, filename: 'Project working note ' + id + '.txt', mime_type: 'text/plain' })
  }
  const byId = new Map(assets.map((asset) => [asset.id, asset]))
  const contentRequests: Array<{
    asset_id: string
    filename: string
    content_type: string
    bytes: number
    sha256: string
  }> = []
  const downloadRequests: string[] = []

  await page.route(
    (url) => url.pathname === `${libraryRoot}/assets`,
    (route) => {
      if (route.request().method() !== 'GET') return route.fallback()
      const category = new URL(route.request().url()).searchParams.get('category')
      return route.fulfill({
        json: { items: category === 'artifacts' ? [] : assets },
      })
    },
  )

  await page.route(
    (url) => /^\/api\/o\/org_fixture\/projects\/project_a\/library\/assets\/[^/]+\/content$/.test(url.pathname),
    (route) => {
      const match = new URL(route.request().url()).pathname.match(/\/assets\/([^/]+)\/content$/)
      const assetId = match ? decodeURIComponent(match[1]) : ''
      const asset = byId.get(assetId)
      const shape = fixtureShape.find((candidate) => candidate.assetId === assetId)
      if (!asset || !shape) {
        return route.fulfill({ status: 404, json: { detail: 'library asset not found' } })
      }
      const bytes = fixtureBytes.get(shape.id)!
      contentRequests.push({
        asset_id: assetId,
        filename: asset.filename,
        content_type: shape.responseType,
        bytes: bytes.byteLength,
        sha256: createHash('sha256').update(bytes).digest('hex'),
      })
      return route.fulfill({
        status: 200,
        body: bytes,
        headers: {
          'Content-Type': shape.responseType,
          'Content-Disposition': `${shape.disposition}; filename="${asset.filename}"`,
          'Content-Length': String(bytes.byteLength),
          'X-Content-Type-Options': 'nosniff',
          'Cache-Control': 'private, no-store',
        },
      })
    },
  )

  await page.route(
    (url) => /^\/api\/o\/org_fixture\/projects\/project_a\/library\/assets\/[^/]+\/download-url$/.test(url.pathname),
    (route) => {
      if (route.request().method() !== 'POST') return route.fallback()
      const match = new URL(route.request().url()).pathname.match(/\/assets\/([^/]+)\/download-url$/)
      const assetId = match ? decodeURIComponent(match[1]) : ''
      const asset = byId.get(assetId)
      if (!asset) return route.fulfill({ status: 404, json: { detail: 'library asset not found' } })
      downloadRequests.push(assetId)
      return route.fulfill({
        json: {
          download_url: `https://pdo-fixture.invalid/download/${asset.id}`,
          filename: asset.filename,
          mime_type: asset.mime_type,
          byte_size: asset.byte_size,
          expires_in_seconds: 60,
        },
      })
    },
  )

  return { contentRequests, downloadRequests }
}

async function gotoProjectFiles(page: Page, view?: 'table') {
  await page.goto(view ? `${projectFilesRoute}?view=${view}` : projectFilesRoute)
  const context = page.getByTestId('project-library-context')
  await expect(context).toBeVisible()
  await expect(context).toHaveAttribute('data-context-state', 'ready')
  await expect(page.getByTestId('project-files-list-pane')).toBeVisible()
}

test('core formats render in the right-dock viewer with bounded DOM and safe markdown', async ({ page }) => {
  test.setTimeout(150_000)
  page.on('download', (download) => void download.cancel())
  const fixture = await installProjectPagesFixture(page)
  const routes = await installFilesRoutes(page)
  const remoteRequests: string[] = []
  page.on('request', (request) => {
    if (request.url().includes('example.invalid')) remoteRequests.push(request.url())
  })

  await gotoProjectFiles(page)
  await page.getByPlaceholder('Search by name, type, chat, or artifact id').fill('.')
  await page.getByLabel('Table view').click()
  await expect(page).toHaveURL(/\?view=table/)

  await page.getByRole('button', { name: 'gfm.md', exact: true }).click()
  await expect(page.getByTestId('project-files-dock-layout')).toBeVisible()
  await expect(page.getByTestId('project-files-list-pane')).toBeVisible()
  await expect(page.getByTestId('project-documents-header')).toBeVisible()
  const gfmTab = page.getByTestId('project-file-tab-asset_gfm')
  await expect(gfmTab).toHaveAttribute('data-document-key', 'project_a:asset_gfm')
  await expect(gfmTab).toHaveAttribute('aria-selected', 'true')
  await expect(page).toHaveURL(/\?view=table/)

  await expect(page.getByRole('heading', { name: 'Launch checklist' })).toBeVisible()
  await expect(page.getByTestId('project-file-preview').locator('code').filter({ hasText: /^inline code$/ })).toBeVisible()
  await expect(page.getByRole('table').getByText('Markdown', { exact: true })).toBeVisible()
  await expect(page.getByRole('img', { name: 'remote image alt' })).toBeVisible()
  await expect(page.locator('[data-testid="project-file-preview"] img[src^="https://"]')).toHaveCount(0)
  await expect(page.locator('[data-testid="project-file-preview"] script')).toHaveCount(0)
  expect(await page.evaluate(() => (window as unknown as Record<string, unknown>).__p1_xss)).toBeUndefined()
  expect(remoteRequests).toEqual([])
  await page.screenshot({ path: path.join(images, '01-dock-markdown.png'), animations: 'disabled' })

  const downloadUrlRequest = page.waitForRequest(
    (request) =>
      request.method() === 'POST' &&
      request.url().endsWith('/library/assets/asset_gfm/download-url'),
  )
  await page.getByTestId('project-file-preview-download').click()
  await downloadUrlRequest
  expect(routes.downloadRequests).toContain('asset_gfm')

  await page.getByRole('button', { name: 'table.docx', exact: true }).click()
  const docxFrame = page.frameLocator('iframe[title="table.docx"]')
  await expect(docxFrame.getByText('Migration checklist')).toBeVisible({ timeout: 20_000 })
  await expect(docxFrame.locator('table')).toHaveCount(1)
  await page.screenshot({ path: path.join(images, '02-dock-docx.png'), animations: 'disabled' })

  await page.getByRole('button', { name: 'sample.pdf', exact: true }).click()
  const pdfFrame = page.locator('iframe[title="sample.pdf"]')
  await expect(pdfFrame).toBeVisible()
  await expect(pdfFrame).toHaveAttribute('src', /^blob:/)
  await page.screenshot({ path: path.join(images, '03-dock-pdf.png'), animations: 'disabled' })

  await page.getByRole('button', { name: 'data.csv', exact: true }).click()
  await expect(page.getByTestId('sheet-stage')).toBeVisible()
  await expect(page.getByTestId('sheet-table').getByRole('columnheader', { name: 'Name' })).toBeVisible()
  await expect(page.getByTestId('sheet-table').getByText('Likes "compute", engines', { exact: true })).toBeVisible()
  await expect(page.getByTestId('sheet-table').getByText('Plan A Plan B', { exact: true })).toBeVisible()
  await page.screenshot({ path: path.join(images, '04-dock-csv.png'), animations: 'disabled' })

  await page.getByRole('button', { name: 'pixel.png', exact: true }).click()
  const image = page.getByTestId('project-file-preview').locator('img[alt="pixel.png"]')
  await expect(image).toBeVisible()
  await expect.poll(() => image.evaluate((node) => (node as HTMLImageElement).naturalWidth)).toBe(2)
  await page.screenshot({ path: path.join(images, '05-dock-image.png'), animations: 'disabled' })

  await page.getByRole('button', { name: 'unsupported.bin', exact: true }).click()
  await expect(page.getByTestId('project-file-preview').getByText("This file can't be previewed in the browser — download it to open it.")).toBeVisible()
  await page.screenshot({ path: path.join(images, '06-dock-unsupported.png'), animations: 'disabled' })

  await page.getByRole('button', { name: 'oversize.txt', exact: true }).click()
  await expect(page.getByTestId('project-file-preview').getByText('This file is too large to preview — download it to open it.')).toBeVisible()
  await page.screenshot({ path: path.join(images, '07-dock-oversize.png'), animations: 'disabled' })

  await page.getByRole('button', { name: 'many-lines.txt', exact: true }).click()
  await expect(page.getByTestId('text-stage-lines')).toHaveAttribute('data-rendered-lines', '2000')
  await expect(page.getByTestId('text-stage-truncated')).toContainText('Showing first 2000 of 2101 lines')
  await page.screenshot({ path: path.join(images, '08-dock-line-cap.png'), animations: 'disabled' })

  await page.getByRole('button', { name: 'wide.csv', exact: true }).click()
  await expect(page.getByTestId('sheet-table')).toHaveAttribute('data-rendered-columns', '50')
  await expect(page.getByTestId('sheet-columns-truncated')).toContainText('Showing first 50 of 60 columns')
  await expect(page.getByTestId('sheet-table').locator('thead th')).toHaveCount(51)
  await page.screenshot({ path: path.join(images, '09-dock-column-cap.png'), animations: 'disabled' })

  const requestedIds = routes.contentRequests.map((request) => request.asset_id)
  expect(requestedIds).not.toContain('asset_bin')
  expect(requestedIds).not.toContain('asset_oversize')
  // Every fetched body was the exact fixture bytes (byte integrity at the browser boundary).
  for (const request of routes.contentRequests) {
    const manifest = sourceManifest().find((entry) => entry.asset_id === request.asset_id)
    expect(manifest).toBeDefined()
    expect(request.bytes).toBe(manifest!.bytes)
    expect(request.sha256).toBe(manifest!.sha256)
  }
  expect(fixture.unexpected).toEqual([])
  writeFileSync(
    path.join(evidence, 'project-files-render-evidence.json'),
    JSON.stringify({
      fixture: 'project-files-viewer',
      source_bytes: sourceManifest(),
      content_requests: routes.contentRequests,
      download_requests: routes.downloadRequests,
      remote_requests: remoteRequests,
      screenshots: [
        '01-dock-markdown.png',
        '02-dock-docx.png',
        '03-dock-pdf.png',
        '04-dock-csv.png',
        '05-dock-image.png',
        '06-dock-unsupported.png',
        '07-dock-oversize.png',
        '08-dock-line-cap.png',
        '09-dock-column-cap.png',
      ],
    }, null, 2),
  )
})

test('dock tabs reuse open documents, select a neighbor on close, and keep list state', async ({ page }) => {
  test.setTimeout(120_000)
  const fixture = await installProjectPagesFixture(page)
  await installFilesRoutes(page, 50)
  await gotoProjectFiles(page, 'table')
  const search = page.getByPlaceholder('Search by name, type, chat, or artifact id')
  await search.fill('.')
  await expect(page.getByLabel('Table view')).toHaveAttribute('aria-pressed', 'true')
  await expect(page).toHaveURL(/\?view=table/)

  await page.getByRole('button', { name: 'gfm.md', exact: true }).click()
  await expect(page.getByTestId('project-files-dock-layout')).toBeVisible()
  await expect(page.getByRole('searchbox', { name: 'Search files' })).toHaveValue('.')
  await expect(page.getByRole('heading', { name: 'Launch checklist' })).toBeVisible()
  const list = page.getByTestId('project-files-dock-list')
  await expect(list.locator('tbody > tr')).toHaveCount(59)
  const dimensions = await page.evaluate(() => {
    const list = document.querySelector('[data-testid="project-files-dock-list"]')!
    const rows = [...list.querySelectorAll('tbody > tr')]
    const scroller = document.querySelector('[data-testid="project-files-dock-scroll"]')!
    const dock = document.querySelector('[data-project-files-dock]')!
    const stage = dock.closest('.pdo-app-shell-stage')!
    const listHeader = document.querySelector('[data-testid="project-files-dock-header"]')!
    const readerHeader = document.querySelector('[data-testid="project-documents-header"]')!
    const search = document.querySelector('[aria-label="Search files"]')!
    const icon = search.parentElement!.querySelector('svg')!
    const select = document.querySelector('[aria-label="File source"]')!
    const row = rows[0].getBoundingClientRect()
    const viewport = scroller.getBoundingClientRect()
    return {
      viewport: { width: window.innerWidth, height: window.innerHeight },
      rowHeight: row.height,
      filenameFontSize: getComputedStyle(rows[0].querySelector('button')!).fontSize,
      rowsFullyVisible: rows.filter((element) => {
        const bounds = element.getBoundingClientRect()
        return bounds.top >= viewport.top && bounds.bottom <= viewport.bottom
      }).length,
      canScroll: scroller.scrollHeight > scroller.clientHeight,
      dockTopInset: dock.getBoundingClientRect().top - stage.getBoundingClientRect().top,
      dockLeftInset: dock.getBoundingClientRect().left - stage.getBoundingClientRect().left,
      headerTopDifference: readerHeader.getBoundingClientRect().top - listHeader.getBoundingClientRect().top,
      headerHeightDifference: readerHeader.getBoundingClientRect().height - listHeader.getBoundingClientRect().height,
      searchWidth: search.getBoundingClientRect().width,
      searchIconInsideGroup: icon.getBoundingClientRect().right <= search.getBoundingClientRect().left + 1,
      filterBelowSearch: select.getBoundingClientRect().top > search.getBoundingClientRect().bottom,
    }
  })
  writeFileSync(path.join(evidence, 'project-files-dock-density.json'), JSON.stringify(dimensions, null, 2))
  await page.getByRole('searchbox', { name: 'Search files' }).fill('')
  await page.screenshot({ path: path.join(images, '12-dock-59-files.png'), animations: 'disabled' })
  await page.getByRole('searchbox', { name: 'Search files' }).fill('.')
  expect(dimensions.rowHeight).toBeLessThanOrEqual(33)
  expect(dimensions.filenameFontSize).toBe('12px')
  expect(dimensions.rowsFullyVisible).toBeGreaterThanOrEqual(19)
  expect(dimensions.canScroll).toBe(true)
  expect(dimensions.dockTopInset).toBeCloseTo(0, 0)
  expect(dimensions.dockLeftInset).toBeCloseTo(0, 0)
  expect(dimensions.headerTopDifference).toBeCloseTo(0, 0)
  expect(dimensions.headerHeightDifference).toBeCloseTo(0, 0)
  expect(dimensions.searchWidth).toBeGreaterThan(175)
  expect(dimensions.searchIconInsideGroup).toBe(true)
  expect(dimensions.filterBelowSearch).toBe(true)
  await page.getByTestId('project-files-dock-scroll').evaluate((element) => { element.scrollTop = element.scrollHeight })
  await expect(list.getByRole('row').last()).toBeInViewport()
  await expect(page.getByRole('heading', { name: 'Launch checklist' })).toBeInViewport()
  await page.getByTestId('project-files-dock-scroll').evaluate((element) => { element.scrollTop = 0 })
  await page.getByRole('button', { name: 'data.csv', exact: true }).click()
  await expect(page.getByTestId('project-file-tabs').getByRole('tab')).toHaveCount(2)
  await expect(page.getByTestId('project-file-tab-asset_csv')).toHaveAttribute('aria-selected', 'true')

  await page.getByTestId('project-file-tab-asset_gfm').click()
  await expect(page.getByTestId('project-file-tab-asset_gfm')).toHaveAttribute('aria-selected', 'true')
  await page.getByRole('button', { name: 'gfm.md', exact: true }).click()
  await expect(page.getByTestId('project-file-tabs').getByRole('tab')).toHaveCount(2)

  await page.getByTestId('project-file-tab-close-asset_gfm').click()
  await expect(page.getByTestId('project-file-tabs').getByRole('tab')).toHaveCount(1)
  await expect(page.getByTestId('project-file-tab-asset_csv')).toHaveAttribute('aria-selected', 'true')
  await expect(page.getByTestId('sheet-stage')).toBeVisible()

  await page.getByTestId('project-file-tab-close-asset_csv').click()
  await expect(page.getByTestId('project-files-dock-layout')).toHaveCount(0)
  await expect(page.getByTestId('project-files-list-pane')).toBeVisible()
  await expect(search).toHaveValue('.')
  await expect(page).toHaveURL(/\?view=table/)
  expect(fixture.unexpected).toEqual([])
})

test('small-screen reader keeps Back returning to the same list state', async ({ page }) => {
  test.setTimeout(90_000)
  await page.setViewportSize({ width: 900, height: 800 })
  const fixture = await installProjectPagesFixture(page)
  await installFilesRoutes(page)
  await gotoProjectFiles(page)
  const search = page.getByPlaceholder('Search by name, type, chat, or artifact id')
  await search.fill('.')
  await page.getByLabel('Table view').click()
  await page.screenshot({ path: path.join(images, '10-small-screen-list.png'), animations: 'disabled' })

  await page.getByRole('button', { name: 'gfm.md', exact: true }).click()
  await expect(page.getByTestId('project-files-mobile-reader')).toBeVisible()
  await expect(page.getByTestId('project-files-list-pane')).toHaveCount(0)
  await expect(page.getByRole('heading', { name: 'Launch checklist' })).toBeVisible()
  await page.screenshot({ path: path.join(images, '11-small-screen-reader.png'), animations: 'disabled' })

  await page.getByTestId('project-file-preview-back').click()
  await expect(page.getByTestId('project-files-list-pane')).toBeVisible()
  await expect(page.getByTestId('project-files-mobile-reader')).toHaveCount(0)
  await expect(search).toHaveValue('.')
  await expect(page).toHaveURL(/\?view=table/)
  expect(fixture.unexpected).toEqual([])
})

test('module-level DOCX sanitizer and CSV parser contracts in the browser', async ({ page }) => {
  test.setTimeout(60_000)
  const fixture = await installProjectPagesFixture(page)
  await gotoProjectFiles(page)
  const result = await page.evaluate(async () => {
    const docx = await import('/src/components/library/project-files/docx-stage.tsx')
    const sheet = await import('/src/components/library/project-files/sheet-stage.tsx')
    const preview = await import('/src/components/library/project-files/preview-load.ts')
    const html = docx.docxDocument(
      '<table><tr><td onclick="alert(1)">Cell</td></tr></table>' +
      '<script>alert(1)</script>' +
      '<a href="https://evil.invalid" style="color:red">link</a>' +
      '<img src="https://evil.invalid/x.png" onerror="alert(1)">' +
      '<img src="data:image/png;base64,AAAA" onload="alert(1)">' +
      '<iframe src="https://evil.invalid/frame"></iframe>',
    )
    const parsed = new DOMParser().parseFromString(html, 'text/html')
    const rows = sheet.parseDelimited('a,"b ""c"", d"\n"x\ny",z\n', ',')
    return {
      hasTable: Boolean(parsed.querySelector('table')),
      tableText: parsed.querySelector('td')?.textContent ?? '',
      scripts: parsed.querySelectorAll('script').length,
      iframes: parsed.querySelectorAll('iframe').length,
      eventAttrs: [...parsed.querySelectorAll('*')].reduce(
        (count, node) => count + [...node.attributes].filter((attr) => attr.name.startsWith('on')).length,
        0,
      ),
      styledOrLinked: parsed.querySelectorAll('[href], [style]').length,
      remoteImgs: [...parsed.querySelectorAll('img')].filter((img) => /^https?:/i.test(img.getAttribute('src') || '')).length,
      dataImgs: [...parsed.querySelectorAll('img')].filter((img) => (img.getAttribute('src') || '').startsWith('data:image/png;base64,')).length,
      csp: html.includes('Content-Security-Policy'),
      cspDefaultNone: html.includes("default-src 'none'"),
      rows,
      tsvDelimiter: sheet.delimiterFor('text/plain', 'table.tsv'),
      svgStrategy: preview.loadStrategyFor('image', 'image/svg+xml', 'icon.svg'),
      rasterStrategy: preview.loadStrategyFor('image', 'image/png', 'pixel.png'),
      textCap: preview.MAX_TEXT_BYTES,
      textLineCap: (await import('/src/components/library/project-files/preview-stages.tsx')).MAX_RENDERED_TEXT_LINES,
      sheetColumnCap: sheet.MAX_SHEET_COLUMNS,
    }
  })
  expect(result.hasTable).toBe(true)
  expect(result.tableText).toBe('Cell')
  expect(result.scripts).toBe(0)
  expect(result.iframes).toBe(0)
  expect(result.eventAttrs).toBe(0)
  expect(result.styledOrLinked).toBe(0)
  expect(result.remoteImgs).toBe(0)
  expect(result.dataImgs).toBe(1)
  expect(result.csp).toBe(true)
  expect(result.cspDefaultNone).toBe(true)
  expect(result.rows).toEqual([
    ['a', 'b "c", d'],
    ['x\ny', 'z'],
  ])
  expect(result.tsvDelimiter).toBe('\t')
  expect(result.svgStrategy).toBe('none')
  expect(result.rasterStrategy).toBe('blob')
  expect(result.textLineCap).toBe(2000)
  expect(result.sheetColumnCap).toBe(50)
  writeFileSync(
    path.join(evidence, 'project-files-module-checks.json'),
    JSON.stringify({ fixture: 'project-files-viewer', module_checks: result }, null, 2),
  )
  expect(fixture.unexpected).toEqual([])
})
