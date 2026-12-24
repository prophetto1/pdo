import { app, BrowserWindow, shell } from 'electron'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const PRODUCT_NAME = 'PDO'
const DEFAULT_URL = 'http://127.0.0.1:8800/'
const START_URL = process.env.PDO_DESKTOP_URL?.trim() || DEFAULT_URL
const VERIFY = process.argv.includes('--verify')
const PRELOAD = path.join(path.dirname(fileURLToPath(import.meta.url)), 'preload.mjs')

function allowedLocalUrl(url) {
  try {
    const parsed = new URL(url)
    return parsed.protocol === 'http:' && (parsed.hostname === '127.0.0.1' || parsed.hostname === 'localhost')
  } catch {
    return false
  }
}

function createWindow() {
  const win = new BrowserWindow({
    width: 1440,
    height: 900,
    minWidth: 1024,
    minHeight: 720,
    title: PRODUCT_NAME,
    autoHideMenuBar: true,
    show: !VERIFY,
    webPreferences: {
      preload: PRELOAD,
      nodeIntegration: false,
      contextIsolation: true,
      sandbox: true,
    },
  })

  win.webContents.setWindowOpenHandler(({ url }) => {
    if (allowedLocalUrl(url)) return { action: 'allow' }
    void shell.openExternal(url)
    return { action: 'deny' }
  })

  win.webContents.on('will-navigate', (event, url) => {
    if (!allowedLocalUrl(url)) {
      event.preventDefault()
      void shell.openExternal(url)
    }
  })

  win.webContents.on('did-fail-load', (_event, code, description, url) => {
    if (VERIFY) {
      console.error(JSON.stringify({ ok: false, product: PRODUCT_NAME, url, code, description }))
      app.exit(1)
      return
    }
    const html = `<!doctype html><html><body style="font:16px sans-serif;padding:32px;background:#111;color:#eee">
      <h1>${PRODUCT_NAME} could not load</h1>
      <p>${description} (${code})</p>
      <p>Start the local web app, then reopen this window.</p>
      <p><code>${START_URL}</code></p>
    </body></html>`
    void win.loadURL(`data:text/html;charset=utf-8,${encodeURIComponent(html)}`)
  })

  void win.loadURL(START_URL)
  return win
}

const gotLock = app.requestSingleInstanceLock()
if (!gotLock) {
  app.quit()
} else {
  app.on('second-instance', () => {
    const win = BrowserWindow.getAllWindows()[0]
    if (!win) return
    if (win.isMinimized()) win.restore()
    win.focus()
  })

  app.whenReady().then(() => {
    const win = createWindow()
    if (!VERIFY) return

    const timer = setTimeout(() => {
      console.error(JSON.stringify({ ok: false, product: PRODUCT_NAME, error: 'timeout' }))
      app.exit(1)
    }, 20000)

    win.webContents.once('did-finish-load', async () => {
      try {
        const title = await win.webContents.executeJavaScript('document.title')
        const href = await win.webContents.executeJavaScript('location.href')
        clearTimeout(timer)
        const ok = typeof title === 'string' && title.length > 0 && String(href).startsWith('http://127.0.0.1:8800')
        console.log(JSON.stringify({ ok, product: PRODUCT_NAME, title, href }))
        app.exit(ok ? 0 : 1)
      } catch (error) {
        clearTimeout(timer)
        console.error(JSON.stringify({ ok: false, product: PRODUCT_NAME, error: String(error) }))
        app.exit(1)
      }
    })
  })

  app.on('window-all-closed', () => {
    app.quit()
  })
}
