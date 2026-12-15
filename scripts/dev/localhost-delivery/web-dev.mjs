// Localhost runs PDO's ordinary Vite configuration with the installed API on its existing origin.
import { execFile } from 'node:child_process'
import { createHash } from 'node:crypto'
import { readFile } from 'node:fs/promises'
import { createRequire } from 'node:module'
import path from 'node:path'
import { promisify } from 'node:util'
import { pathToFileURL } from 'node:url'

const [rootArgument, releaseArgument, portArgument, check] = process.argv.slice(2)
const root = path.resolve(rootArgument)
const releaseFile = path.resolve(releaseArgument)
const port = Number(portArgument)
if (!Number.isInteger(port) || port < 1 || port > 65535) throw new Error('Invalid loopback port')
const artifact = JSON.parse(await readFile(releaseFile, 'utf8'))
const git = promisify(execFile)
const entry = '/src/main.tsx'
const origin = 'http://127.0.0.1:' + port
const owner = { web_mode: 'primary-worktree', web_root: root, api_commit: artifact.commit }
const requireFromProduct = createRequire(path.join(root, 'package.json'))
const { createServer, loadConfigFromFile } = await import(pathToFileURL(requireFromProduct.resolve('vite')).href)
const configFile = path.join(root, 'vite.config.ts')

async function primaryCommit() {
  const { stdout } = await git('git', ['-C', root, 'rev-parse', '--verify', 'HEAD'], { windowsHide: true })
  return stdout.trim()
}

function json(res, status, data) {
  res.writeHead(status, { 'Content-Type': 'application/json', 'Cache-Control': 'no-store' })
  res.end(JSON.stringify(data))
}

const localMetadata = {
  name: 'pdo-local-development-metadata',
  enforce: 'pre',
  configureServer(server) {
    server.middlewares.use(async (req, res, next) => {
      const pathname = (req.url ?? '/').split('?')[0]
      if (req.headers.host?.toLowerCase() === 'localhost:' + port) {
        res.writeHead(307, { Location: origin + (req.url?.startsWith('/') ? req.url : '/') })
        res.end()
        return
      }
      if (pathname === '/__pdo_local_runtime.json') return json(res, 200, owner)
      if (pathname !== '/release.json') return next()
      try {
        // Hash the HTTP representation, including Vite's generated imports and source map.
        const response = await fetch(origin + entry, { signal: AbortSignal.timeout(45000) })
        if (!response.ok || !response.headers.get('content-type')?.includes('javascript')) {
          throw new Error('Vite entry returned ' + response.status + ' ' + response.headers.get('content-type'))
        }
        const bytes = Buffer.from(await response.arrayBuffer())
        json(res, 200, {
          ...artifact, ...owner, web_base_commit: await primaryCommit(), entry,
          entry_sha256: createHash('sha256').update(bytes).digest('hex'),
        })
      } catch (error) {
        server.config.logger.warn('PDO entry check: ' + error.message)
        json(res, 503, { ...owner, error: 'Local frontend entry is not ready' })
      }
    })
  },
}

if (check === '--check') {
  const config = await loadConfigFromFile({ command: 'serve', mode: 'development' }, configFile, root)
  if (!config || !(await readFile(path.join(root, 'index.html'), 'utf8')).includes(entry)) {
    throw new Error('Could not load the primary PDO frontend')
  }
  await primaryCommit()
} else {
  const workspace = path.resolve(root, '../..')
  const cacheDir = path.join(path.dirname(releaseFile), 'vite-primary-cache')
  const server = await createServer({
    root, configFile, cacheDir,
    plugins: [localMetadata],
    server: {
      host: '127.0.0.1', port, strictPort: true,
      fs: { strict: true, allow: [root, path.join(workspace, 'packages'), path.join(workspace, 'node_modules'), cacheDir] },
    },
  })
  await server.listen()
}
