import type { Page } from '@playwright/test'

export async function installDeterministicRoomSocket(page: Page, messages: Array<Record<string, unknown>> = []) {
  await page.addInitScript((history) => {
    document.cookie = 'pdo_csrf=fixture-csrf-token; Path=/; SameSite=Lax'
    class DeterministicWebSocket extends EventTarget {
      static readonly CONNECTING = 0
      static readonly OPEN = 1
      static readonly CLOSING = 2
      static readonly CLOSED = 3
      readonly url: string
      readonly protocol = ''
      readonly extensions = ''
      readonly bufferedAmount = 0
      readonly binaryType = 'blob'
      readyState = DeterministicWebSocket.CONNECTING
      onopen: ((event: Event) => void) | null = null
      onmessage: ((event: MessageEvent) => void) | null = null
      onerror: ((event: Event) => void) | null = null
      onclose: ((event: CloseEvent) => void) | null = null

      constructor(url: string | URL) {
        super()
        this.url = String(url)
        queueMicrotask(() => {
          this.readyState = DeterministicWebSocket.OPEN
          const open = new Event('open')
          this.dispatchEvent(open)
          this.onopen?.(open)
          const parsed = new URL(this.url)
          const scopeReady = new MessageEvent('message', {
            data: JSON.stringify({
              type: 'scope_ready',
              data: {
                organization_public_id: parsed.searchParams.get('organization_public_id'),
                project_public_id: parsed.searchParams.get('project_public_id'),
                session_hash: parsed.searchParams.get('session_hash'),
                chat_hash: parsed.searchParams.get('chat_hash'),
              },
            }),
          })
          this.dispatchEvent(scopeReady)
          this.onmessage?.(scopeReady)
          if (history.length > 0) {
            const transcript = new MessageEvent('message', {
              data: JSON.stringify({ type: 'history_batch', messages: history }),
            })
            this.dispatchEvent(transcript)
            this.onmessage?.(transcript)
          }
        })
      }

      send(_data: string | ArrayBufferLike | Blob | ArrayBufferView) {}

      close(code = 1000, reason = '') {
        this.readyState = DeterministicWebSocket.CLOSED
        const close = new CloseEvent('close', { code, reason, wasClean: true })
        this.dispatchEvent(close)
        this.onclose?.(close)
      }
    }

    Object.defineProperty(window, 'WebSocket', {
      configurable: true,
      value: DeterministicWebSocket,
      writable: true,
    })
  }, messages)
}
