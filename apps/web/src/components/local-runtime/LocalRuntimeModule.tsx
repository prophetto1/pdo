import { useEffect, useRef, useState, useSyncExternalStore } from 'react'
import { createPortal } from 'react-dom'
import { useQuery } from '@tanstack/react-query'
import { Laptop, Monitor, Plus, RefreshCw } from 'lucide-react'
import {
  AlertDialog, AlertDialogCancel, AlertDialogContent, AlertDialogDescription,
  AlertDialogFooter, AlertDialogHeader, AlertDialogTitle,
} from '@/components/ui/alert-dialog'
import { Button } from '@/components/ui/button'
import { IconTooltip } from '@/components/ui/icon-tooltip'
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle, SheetTrigger } from '@/components/ui/sheet'
import { cn } from '@/lib/cn'
import type { LibraryScope } from '@/lib/library-route-state'
import { listRuntimeBindings, revokeRuntimeBinding, type RuntimeBinding } from '@/lib/local-runtime-api'
import { bindingContact, inventoryStatus, projectComputersStatusLabel, runtimeStatusLabel, type RuntimeStatus } from '@/lib/local-runtime-status'
import { useRuntimeHeaderElement } from './LocalRuntimeHeaderSlot'
import { RuntimeEnrollment } from './RuntimeEnrollment'

const railRange = '(min-width: 640px) and (max-width: 1099px)'
function subscribePlacement(update: () => void) {
  const query = window.matchMedia(railRange)
  query.addEventListener('change', update)
  return () => query.removeEventListener('change', update)
}
const useRailPlacement = () => useSyncExternalStore(subscribePlacement,
  () => window.matchMedia(railRange).matches, () => false)

function StatusDot({ state }: { state: RuntimeStatus }) {
  return <span aria-hidden="true" className={cn('inline-block size-2 shrink-0 rounded-full bg-muted-foreground',
    state === 'recent' && 'bg-emerald-500', state === 'waiting' && 'bg-amber-500',
    ['offline', 'stale', 'unknown'].includes(state) && 'bg-destructive')} />
}

export function LocalRuntimeModule({ principalId, scope, projectName, expanded, dotOnly = false }: {
  principalId: string; scope: LibraryScope; projectName: string; expanded: boolean; dotOnly?: boolean
}) {
  const header = useRuntimeHeaderElement()
  const inRail = useRailPlacement()
  const [open, setOpen] = useState(false)
  const [setup, setSetup] = useState(false)
  const [selected, setSelected] = useState<RuntimeBinding | null>(null)
  const [revoking, setRevoking] = useState(false)
  const [revokeError, setRevokeError] = useState('')
  const revokeInFlight = useRef(false)
  const trigger = useRef<HTMLButtonElement>(null)
  const inventory = useQuery({
    queryKey: ['local-runtime-bindings', principalId, scope.organizationPublicId, scope.projectPublicId],
    queryFn: ({ signal }) => listRuntimeBindings(scope, signal),
    staleTime: 10_000,
    retry: false,
    refetchInterval: (query) => {
      if (query.state.error) return false
      if (open) return 10_000
      return query.state.data?.items.some((item) => item.status === 'active') ? 30_000 : false
    },
    refetchIntervalInBackground: false,
  })
  const data = inventory.data
  const serverNow = () => data ? Date.parse(data.observed_at) + performance.now() - data.receivedAt : Date.now()
  const now = serverNow()
  const states = data?.items.map((item) => bindingContact(item, now, data.stale_after_seconds)) ?? []
  const state: RuntimeStatus = inventory.isError || inventory.isPaused ? 'unknown'
    : data ? inventoryStatus(states, data.enrollment_available) : 'checking'
  const [, tick] = useState(0)
  // A silent connection must age out even while the next HTTP response is pending.
  useEffect(() => {
    if (!data) return
    const elapsed = performance.now() - data.receivedAt
    const serverTime = Date.parse(data.observed_at) + elapsed
    const deadlines = data.items.filter((b) => bindingContact(b, serverTime, data.stale_after_seconds) === 'recent')
      .map((b) => Math.max(Date.parse(b.last_connected_at!), b.last_seen_at ? Date.parse(b.last_seen_at) : 0) + data.stale_after_seconds * 1000)
    const timers = deadlines.map((deadline) => window.setTimeout(() => tick((value) => value + 1), deadline - serverTime + 1))
    return () => timers.forEach(window.clearTimeout)
  }, [data])

  function changeOpen(next: boolean) {
    setOpen(next)
    setSetup(false)
    setSelected(null)
    setRevokeError('')
    if (next) void inventory.refetch()
  }

  async function revoke() {
    if (!selected || revokeInFlight.current || !data?.can_manage) return
    revokeInFlight.current = true
    setRevoking(true)
    setRevokeError('')
    try {
      await revokeRuntimeBinding(scope, selected.binding_id)
      setSelected(null)
      await inventory.refetch()
    } catch {
      setRevokeError('PDO could not confirm revocation. Check the device status before trying again.')
      void inventory.refetch()
    } finally {
      revokeInFlight.current = false
      setRevoking(false)
    }
  }

  const statusLabel = dotOnly ? projectComputersStatusLabel[state] : runtimeStatusLabel[state]
  const name = dotOnly ? `Project computers: ${statusLabel}` : `Local Runtime, ${statusLabel}`
  const triggerButton = (
    <SheetTrigger render={<button ref={trigger} type="button" />} aria-label={name} title={dotOnly ? undefined : name}
      data-testid="local-runtime-trigger" data-placement={inRail ? 'rail' : 'header'}
      className={cn(dotOnly
        ? 'inline-flex h-8 min-h-8 w-8 shrink-0 items-center justify-center rounded-md outline-none hover:bg-muted focus-visible:outline-2 focus-visible:outline-ring'
        : 'inline-flex min-h-10 min-w-10 shrink-0 items-center gap-2 rounded-md px-2 text-xs font-medium hover:bg-muted focus-visible:outline-2 focus-visible:outline-ring',
        !dotOnly && inRail && expanded && 'w-full justify-start text-sm', !dotOnly && inRail && !expanded && 'justify-center px-1',
        dotOnly && inRail && expanded && 'w-full')}>
      {dotOnly ? <StatusDot state={state} /> : <>
        <Laptop aria-hidden="true" className="size-4 shrink-0" />
        {(!inRail || expanded) && <span>Local Runtime</span>}
        <StatusDot state={state} />
        {!inRail && <span className="hidden font-normal text-muted-foreground min-[1100px]:inline">{runtimeStatusLabel[state]}</span>}
      </>}
    </SheetTrigger>
  )
  const button = dotOnly ? <IconTooltip label={name}>{triggerButton}</IconTooltip> : triggerButton

  return (
    <Sheet open={open} onOpenChange={changeOpen}>
      {inRail || !header ? button : createPortal(button, header)}
      <SheetContent side="right" finalFocus={() => trigger.current}
        className="w-full gap-0 overflow-y-auto overscroll-contain sm:max-w-[460px] motion-reduce:duration-0 [&>button]:grid [&>button]:size-10 [&>button]:place-items-center">
        <SheetHeader className="border-b border-border px-5 py-4 pr-16">
          <SheetTitle>{dotOnly ? 'Project computers' : 'Local Runtime'}</SheetTitle>
          <SheetDescription>Connect a Windows computer to {projectName} for status and diagnostics. Your files stay on the computer.</SheetDescription>
        </SheetHeader>
        {open && <div className="space-y-5 p-5">
          {inventory.isError || inventory.isPaused ? (
            <div role="alert" className="space-y-3 text-sm">
              <p>PDO could not read this project's computer connections.</p>
              <Button type="button" variant="outline" onClick={() => void inventory.refetch()}>Try again</Button>
            </div>
          ) : !data ? <p role="status" className="text-sm text-muted-foreground">Checking computers…</p>
          : setup && data.can_manage ? (
            <RuntimeEnrollment key={String(data.enrollment_available)} scope={scope} enrollmentAvailable={data.enrollment_available}
              allowInsecureLoopback={data.allow_insecure_loopback} serverNow={serverNow}
              surfaceLabel={dotOnly ? 'Project computers' : 'Local Runtime'}
              onBack={() => { setSetup(false); void inventory.refetch() }} />
          ) : <>
            <div className="flex items-center justify-between gap-2">
              {!dotOnly && <h3 className="text-sm font-semibold">Project computers</h3>}
              <Button type="button" size="sm" variant="ghost" className={cn('min-h-10', dotOnly && 'ml-auto')} disabled={inventory.isFetching}
                onClick={() => void inventory.refetch()}><RefreshCw aria-hidden="true" /> Check status</Button>
            </div>
            {!data.items.length && <p className="text-sm text-muted-foreground">No Windows computer has been paired with this project.</p>}
            <ul className="space-y-3">
              {data.items.map((item, i) => <li key={item.binding_id} className="space-y-3 rounded-lg border border-border p-3">
                <div className="flex items-start gap-3">
                  <Monitor aria-hidden="true" className="mt-1 size-5 shrink-0 text-muted-foreground" />
                  <div className="min-w-0">
                    <p className="break-words text-sm font-semibold">{item.machine_label}</p>
                    <p className="mt-1 flex items-center gap-2 text-xs"><StatusDot state={states[i]} />{dotOnly ? projectComputersStatusLabel[states[i]] : runtimeStatusLabel[states[i]]}</p>
                  </div>
                </div>
                <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-1 text-xs">
                  <dt className="text-muted-foreground">Companion</dt><dd>Windows · {item.runtime_version}</dd>
                  <dt className="text-muted-foreground">Last contact</dt><dd>{item.last_seen_at || item.last_connected_at
                    ? new Date(Math.max(Date.parse(item.last_seen_at || '1970-01-01'), Date.parse(item.last_connected_at || '1970-01-01'))).toLocaleString()
                    : 'Awaiting first connection'}</dd>
                </dl>
                {item.status === 'active' && states[i] !== 'recent' && <p className="text-xs text-muted-foreground">
                  Run <code>pdo-local-runtime run</code> on {item.machine_label}, then choose Check status.
                </p>}
                <details className="text-xs text-muted-foreground">
                  <summary className="cursor-pointer">Connection details</summary>
                  <p className="mt-2 break-all">Installation · {item.installation_id}</p>
                  <p className="mt-1 break-all">Project · {scope.projectPublicId}</p>
                  {item.capabilities.length > 0 && <ul className="mt-2 list-inside list-disc">{item.capabilities.map((cap) => <li key={cap}>{cap}</li>)}</ul>}
                </details>
                {data.can_manage && item.status === 'active' && <Button type="button" size="sm" variant="outline" className="min-h-10"
                  onClick={() => { setRevokeError(''); setSelected(item) }}>Revoke access</Button>}
              </li>)}
            </ul>
            {!data.enrollment_available && <p role="status" className="rounded-md border border-border bg-muted/50 p-3 text-sm">
              Computer pairing is unavailable on this PDO installation. Its runtime gateway needs a connection address.
            </p>}
            {data.can_manage && <Button type="button" className="min-h-10" onClick={() => setSetup(true)}>
              <Plus aria-hidden="true" /> {data.enrollment_available ? 'Pair a computer' : 'Set up a computer'}
            </Button>}
            {!data.can_manage && <p className="text-xs text-muted-foreground">Project owners and editors manage computer access.</p>}
            {revokeError && !selected && <p role="alert" className="text-sm text-destructive">{revokeError}</p>}
          </>}
        </div>}
        {selected && open && <AlertDialog open onOpenChange={(next) => { if (!next && !revoking) setSelected(null) }}>
          <AlertDialogContent>
            <AlertDialogHeader>
              <AlertDialogTitle>Revoke access for {selected.machine_label}?</AlertDialogTitle>
              <AlertDialogDescription>This computer will lose access to {projectName}. Pair it again to reconnect.</AlertDialogDescription>
            </AlertDialogHeader>
            {revokeError && <p role="alert" className="text-sm text-destructive">{revokeError}</p>}
            <AlertDialogFooter>
              <AlertDialogCancel disabled={revoking}>Cancel</AlertDialogCancel>
              <Button type="button" variant="destructive" disabled={revoking} onClick={() => void revoke()}>{revoking ? 'Revoking…' : 'Revoke access'}</Button>
            </AlertDialogFooter>
          </AlertDialogContent>
        </AlertDialog>}
      </SheetContent>
    </Sheet>
  )
}
