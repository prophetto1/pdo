import assert from 'node:assert/strict'
import { createRequire } from 'node:module'
import path from 'node:path'
import test from 'node:test'
import { fileURLToPath, pathToFileURL } from 'node:url'

const repoRoot = path.resolve(
  path.dirname(fileURLToPath(import.meta.url)),
  '..',
  '..',
  '..',
  '..',
)
const webRequire = createRequire(path.join(repoRoot, 'apps/web/package.json'))
const viteModuleUrl = pathToFileURL(webRequire.resolve('vite'))

test('legacy Home opens the single Projects table and preserves explicit project actions', async () => {
  const { createServer } = await import(viteModuleUrl.href)
  const server = await createServer({
    appType: 'custom',
    logLevel: 'silent',
    root: path.join(repoRoot, 'apps/web'),
    server: { middlewareMode: true },
  })

  try {
    const routes = await server.ssrLoadModule('/src/lib/app-routes.ts')
    const compat = await server.ssrLoadModule('/src/lib/home-route-compat.ts')

    assert.equal(
      routes.ORGANIZATION_PROJECT_ROUTE_PATTERNS.home,
      '/o/:organizationPublicId/home',
    )
    assert.equal(
      routes.organizationHomeRoute({ organizationPublicId: 'wsp_org 1' }),
      '/o/org%201/home',
    )
    assert.equal(
      compat.legacyHomeDestination({
        organizationPublicId: 'org-1',
        search: '',
      }),
      '/o/org-1/projects',
    )
    assert.equal(
      compat.legacyHomeDestination({
        organizationPublicId: 'org-1',
        search: '?ignored=1',
      }),
      '/o/org-1/projects',
    )
    assert.equal(
      compat.legacyHomeDestination({
        organizationPublicId: 'org-1',
        search: '?new=project&attach=project-2',
      }),
      '/o/org-1/projects/new',
    )
    assert.equal(
      compat.legacyHomeDestination({
        organizationPublicId: 'org-1',
        search: '?attach=project /2',
      }),
      '/o/org-1/projects?attach=project+%2F2',
    )
  } finally {
    await server.close()
  }
})
