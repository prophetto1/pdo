import { Buffer } from 'node:buffer'
import fs from 'node:fs'
import path from 'node:path'

export const PDO_MAX_HTTP_HEADER_BYTES = 1_048_576

const installedServers = new WeakSet()
const overflowCode = 'HPE_HEADER_OVERFLOW'
const recoveryHtml = `<!doctype html>
<html lang="en">
  <head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <title>PDO local browser data needs attention</title>
    <style>
      :root { color-scheme: light; font-family: Inter, ui-sans-serif, system-ui, sans-serif; }
      * { box-sizing: border-box; }
      body { margin: 0; min-height: 100vh; display: grid; place-items: center; background: #f2efe8; color: #1f2933; }
      main { width: min(42rem, calc(100% - 2rem)); padding: 2.5rem; border: 1px solid #c9c2b5; background: #fffdf8; box-shadow: 0 1.25rem 3rem rgb(50 45 35 / 12%); }
      .eyebrow { margin: 0 0 0.75rem; color: #6b6255; font-size: 0.75rem; font-weight: 700; letter-spacing: 0.14em; text-transform: uppercase; }
      h1 { margin: 0; max-width: 16ch; font: 600 clamp(2rem, 6vw, 3.5rem) / 0.98 Georgia, serif; letter-spacing: -0.04em; }
      p, li { font-size: 1rem; line-height: 1.6; }
      ol { padding-left: 1.25rem; }
      code { padding: 0.12rem 0.35rem; border-radius: 0.2rem; background: #eee9df; }
      .note { margin-bottom: 0; color: #6b6255; }
    </style>
  </head>
  <body>
    <main>
      <p class="eyebrow">PDO local development</p>
      <h1>Saved browser data is blocking port 8800.</h1>
      <p>Your browser sent more host-wide request data than the local development server safely accepts. The application and API may still be healthy.</p>
      <ol>
        <li>Open your browser's site-data or cookie settings.</li>
        <li>Remove saved data for <code>127.0.0.1</code>.</li>
        <li>Reload <code>http://127.0.0.1:8800</code> and sign in again if requested.</li>
      </ol>
      <p class="note">The server returned this recovery page instead of a blank response. No cookie or request value was logged or displayed.</p>
    </main>
  </body>
</html>
`
const recoveryBody = Buffer.from(recoveryHtml, 'utf8')
const recoveryHead = Buffer.from(
  [
    'HTTP/1.1 431 Request Header Fields Too Large',
    'Content-Type: text/html; charset=utf-8',
    `Content-Length: ${recoveryBody.byteLength}`,
    'Cache-Control: no-store, max-age=0',
    'Connection: close',
    "Content-Security-Policy: default-src 'none'; style-src 'unsafe-inline'",
    'Referrer-Policy: no-referrer',
    'X-Content-Type-Options: nosniff',
    '',
    '',
  ].join('\r\n'),
  'utf8',
)
const recoveryResponse = Buffer.concat([recoveryHead, recoveryBody])

export function pdoHeaderOverflowRecoveryPlugin() {
  return {
    name: 'pdo-header-overflow-recovery',
    configureServer(server) {
      installHeaderOverflowRecovery(server.httpServer, server.config?.logger)
    },
    configurePreviewServer(server) {
      assertPreviewOutputExists(server.config)
      installHeaderOverflowRecovery(server.httpServer, server.config?.logger)
    },
  }
}

export function assertPreviewOutputExists(config, argv = process.argv) {
  const viteBinSuffix = path.normalize('bin/vite.js')
  const isVitePreviewCli = argv[1]?.endsWith(viteBinSuffix) && argv[2] === 'preview'
  if (!isVitePreviewCli) {
    return
  }

  const clientOutDir = config.environments?.client?.build?.outDir ?? config.build?.outDir
  if (!clientOutDir) {
    return
  }

  const distDir = path.resolve(config.root, clientOutDir)
  if (!fs.existsSync(distDir)) {
    throw new Error(`The directory "${clientOutDir}" does not exist. Did you build your project?`)
  }
}

export function installHeaderOverflowRecovery(httpServer, logger = console) {
  if (!httpServer || installedServers.has(httpServer)) {
    return
  }

  const originalClientErrorListeners = httpServer.listeners('clientError')

  httpServer.removeAllListeners('clientError')
  httpServer.on('clientError', function pdoClientError(error, socket) {
    if (error?.code !== overflowCode) {
      if (originalClientErrorListeners.length > 0) {
        for (const listener of originalClientErrorListeners) {
          listener.call(httpServer, error, socket)
        }
      } else if (socket?.writable && !socket.destroyed) {
        socket.end('HTTP/1.1 400 Bad Request\r\nConnection: close\r\n\r\n')
      }
      return
    }

    logger?.warn?.(
      '[pdo-web] Rejected request headers above the local 1 MiB ceiling; served the 431 recovery page.',
    )
    if (socket?.writable && !socket.destroyed) {
      socket.end(recoveryResponse)
    }
  })
  installedServers.add(httpServer)
}
