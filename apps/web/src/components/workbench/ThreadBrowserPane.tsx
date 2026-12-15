import { useEffect, useRef, useState, type MouseEvent, type ReactNode } from 'react'
import { useQuery } from '@tanstack/react-query'
import { useParams, useSearchParams } from 'react-router'
import { Button } from '@/components/ui/button'
import type { SessionFeatureScope } from '@/lib/session-activity-route'
import { changeThreadBrowserControl, clickThreadBrowser, listThreadBrowsers, readThreadBrowser, threadBrowserPath, type ThreadBrowserTab } from '@/lib/thread-browser-api'

// Adapted from OpenAgents' useBrowserControl. A separate lease belongs to each mounted view.
function useThreadControl(path: string, refresh: () => void) {
  const [token] = useState(() => crypto.randomUUID())
  const [controlling, setControlling] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const generation = useRef(0)
  const held = useRef(false)
  useEffect(() => {
    ++generation.current
    const release = () => {
      if (held.current) {
        held.current = false
        void changeThreadBrowserControl(path, 'release', token, true).catch(() => {})
      }
    }
    window.addEventListener('pagehide', release)
    return () => {
      ++generation.current
      window.removeEventListener('pagehide', release)
      release()
    }
  }, [path, token])
  useEffect(() => {
    if (!controlling) return
    const version = generation.current
    const id = window.setInterval(() => {
      void changeThreadBrowserControl(path, 'renew', token).catch(() => {
        if (version === generation.current) {
          held.current = false
          setControlling(false)
          setError('Browser control expired. Take over again to interact.')
          refresh()
        }
      })
    }, 10000)
    return () => window.clearInterval(id)
  }, [controlling, path, token, refresh])
  async function toggle() {
    const version = generation.current
    const claim = !held.current
    setBusy(true)
    setError('')
    try {
      await changeThreadBrowserControl(path, claim ? 'claim' : 'release', token)
      if (generation.current !== version) {
        if (claim) await changeThreadBrowserControl(path, 'release', token, true)
        return
      }
      held.current = claim
      setControlling(claim)
      refresh()
    } catch (e) {
      if (version === generation.current) setError(e instanceof Error ? e.message : 'Browser control is unavailable.')
    } finally {
      if (version === generation.current) setBusy(false)
    }
  }
  async function click(event: MouseEvent<HTMLButtonElement>) {
    if (!held.current || busy) return
    const viewport = event.currentTarget.getBoundingClientRect()
    const center = event.detail === 0
    const x = center ? 0.5 : (event.clientX - viewport.left) / viewport.width
    const y = center ? 0.5 : (event.clientY - viewport.top) / viewport.height
    setBusy(true)
    setError('')
    try {
      await clickThreadBrowser(path, token, x, y)
      refresh()
    } catch (e) {
      setError(e instanceof Error ? e.message : 'The browser could not receive this click.')
    } finally { setBusy(false) }
  }
  return { controlling, busy, error, toggle, click }
}

function LiveTab({ tab, path, canControl }: { tab: ThreadBrowserTab; path: string; canControl: boolean }) {
  const frame = useQuery({
    queryKey: ['thread-browser-frame', path],
    queryFn: ({ signal }) => readThreadBrowser(path, signal),
    refetchInterval: 1500,
    retry: false,
    gcTime: 0,
  })
  const controls = useThreadControl(path, frame.refetch)
  const current = frame.data?.controller ?? tab.controller
  const activelyDriving = controls.controlling && current === 'you'
  const controller = current === 'runtime' ? tab.runtime : activelyDriving ? 'You' : current === 'you' ? 'Your other view' : 'Another operator'
  return (
    <section aria-label="Shared thread browser" data-tab-id={tab.id} className="flex h-full min-h-0 flex-col">
      <div className="flex min-h-10 items-center gap-3 border-b px-3">
        <div role="tablist" aria-label="Conversation browser tabs" className="min-w-0 flex-1">
          <button className="truncate border-b-2 border-primary py-2 text-sm font-medium focus-visible:outline" role="tab" aria-selected="true" aria-controls={'browser-frame-' + tab.id} onClick={() => void frame.refetch()} type="button">{tab.title}</button>
        </div>
        <span role="status" aria-label="Current controller" className="text-xs text-muted-foreground">Control: {controller}</span>
        {canControl && <Button type="button" size="sm" variant="outline" onClick={() => void controls.toggle()} disabled={controls.busy || (!controls.controlling && current !== 'runtime')}>
          {controls.controlling ? 'Hand back' : 'Take over'}
        </Button>}
      </div>
      {controls.error && <p role="alert" className="px-3 py-1 text-sm">{controls.error}</p>}
      {frame.isError ? <div className="p-3"><p>The runtime browser is unavailable.</p><Button type="button" onClick={() => void frame.refetch()}>Reconnect to tab</Button></div> :
        frame.data ? <div id={'browser-frame-' + tab.id} role="tabpanel" aria-label={tab.title} className="min-h-0 overflow-auto">
          <button className="block w-fit max-w-full p-0 focus-visible:outline" type="button" aria-label={'Interact with ' + tab.title}
            disabled={!activelyDriving || controls.busy} onClick={e => void controls.click(e)}>
            <img className="block h-auto max-w-full" alt={tab.title + ' live view'} src={'data:image/png;base64,' + frame.data.png} />
          </button>
        </div> : <p role="status" className="p-3">Opening browser tab…</p>}
    </section>
  )
}

function ConversationTabs({ path, preview }: { path: string; preview: ReactNode }) {
  const list = useQuery({
    queryKey: ['thread-browser-tabs', path],
    queryFn: ({ signal }) => listThreadBrowsers(path, signal),
    refetchInterval: 5000,
    retry: false,
    gcTime: 0,
  })
  if (list.isError) return <div className="p-3"><p>Conversation browser unavailable.</p><Button type="button" onClick={() => void list.refetch()}>Reconnect</Button></div>
  if (!list.data) return <p role="status" className="p-3">Checking conversation tabs…</p>
  const tab = list.data.items[0]
  return tab ? <LiveTab key={tab.id} tab={tab} path={path + '/' + encodeURIComponent(tab.id)} canControl={list.data.can_control} /> : preview
}

export function ThreadBrowserPane({ scope, children }: { scope: SessionFeatureScope; children: ReactNode }) {
  const params = useParams()
  const [search] = useSearchParams()
  const chat = params.chatHash || search.get('chat')
  if (!chat) return children
  const path = threadBrowserPath(scope, chat)
  return <ConversationTabs key={path} path={path} preview={children} />
}
