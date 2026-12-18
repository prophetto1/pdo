import { useEffect, useRef, useState } from 'react'
import { ArrowLeft, Check, Copy } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import type { LibraryScope } from '@/lib/library-route-state'
import { createRuntimeGrant, type RuntimeGrant } from '@/lib/local-runtime-api'
import { runtimePairingCommands } from '@/lib/local-runtime-status'
import { PdoApiError } from '@/lib/pdo-api'
import { RuntimeSetupCommand } from './RuntimeSetupCommand'

type Props = {
  scope: LibraryScope
  enrollmentAvailable: boolean
  allowInsecureLoopback: boolean
  serverNow: () => number
  onBack: () => void
  surfaceLabel?: string
}

export function RuntimeEnrollment({ scope, enrollmentAvailable, allowInsecureLoopback, serverNow, onBack, surfaceLabel = 'Local Runtime' }: Props) {
  const [grant, setGrant] = useState<RuntimeGrant | null>(null)
  const [pending, setPending] = useState(false)
  const [error, setError] = useState('')
  const [reveal, setReveal] = useState(false)
  const [copied, setCopied] = useState(false)
  const controller = useRef<AbortController | null>(null)
  const expiry = useRef<number | undefined>(undefined)
  useEffect(() => () => {
    controller.current?.abort()
    window.clearTimeout(expiry.current)
  }, [])

  async function generate() {
    if (!enrollmentAvailable || controller.current) return
    const request = new AbortController()
    controller.current = request
    setPending(true)
    setError('')
    try {
      const next = await createRuntimeGrant(scope, request.signal)
      if (request.signal.aborted) return
      const remaining = Date.parse(next.expires_at) - serverNow()
      if (!(remaining > 0)) throw new Error('Expired enrollment')
      setGrant(next)
      expiry.current = window.setTimeout(() => {
        setGrant(null)
        setReveal(false)
        setCopied(false)
        setError('The pairing code expired. Create a new code to continue.')
      }, remaining)
    } catch (cause) {
      if (!request.signal.aborted) setError(cause instanceof PdoApiError && cause.status === 403
        ? `Your project access changed. Reopen ${surfaceLabel} to check your permissions.`
        : 'PDO could not issue a pairing code. Check the connection service and try again.')
    } finally {
      if (!request.signal.aborted) setPending(false)
      controller.current = null
    }
  }

  async function copyCode() {
    if (!grant || serverNow() >= Date.parse(grant.expires_at)) return
    try {
      await navigator.clipboard.writeText(grant.enrollment_secret)
      setCopied(true)
    } catch {
      setReveal(true)
      setError('Clipboard unavailable. Select the pairing code and copy it manually.')
    }
  }

  const commands = grant ? runtimePairingCommands(grant, allowInsecureLoopback) : null
  const command = commands?.primary ?? null
  return (
    <section className="space-y-5">
      <Button type="button" variant="ghost" onClick={onBack} className="min-h-10"><ArrowLeft aria-hidden="true" /> Computers</Button>
      <div>
        <h3 className="font-semibold">Pair a Windows computer</h3>
        <p className="mt-1 text-sm text-muted-foreground">Use PDO's Windows companion on the computer you want to connect to this project.</p>
      </div>
      <details className="rounded-lg border border-border p-3 text-sm" open={!enrollmentAvailable || undefined}>
        <summary className="cursor-pointer font-medium">Install the companion</summary>
        <p className="mt-3">From the PDO source folder on Windows, use Python 3.11 or newer.</p>
        <div className="mt-2"><RuntimeSetupCommand command={'py -m pip install .\\services\\local-runtime'} label="installation command" /></div>
      </details>
      {grant ? <>
        <div className="space-y-2">
          <p className="text-sm">Run this command in PowerShell, then enter the one-use code at the secret prompt.</p>
          {command && <RuntimeSetupCommand command={command} label="enrollment command" />}
          {commands?.legacy && <details className="rounded-lg border border-border p-3 text-sm">
            <summary className="cursor-pointer font-medium">Legacy gRPC command</summary>
            <div className="mt-2"><RuntimeSetupCommand command={commands.legacy} label="legacy enrollment command" /></div>
          </details>}
          <label className="block text-sm font-medium" htmlFor="pdo-runtime-pair-code">Pairing code</label>
          <Input id="pdo-runtime-pair-code" type={reveal ? 'text' : 'password'} readOnly autoComplete="off" spellCheck={false} value={grant.enrollment_secret} />
          <div className="flex flex-wrap items-center gap-2">
            <Button type="button" className="min-h-10" variant="outline" onClick={() => void copyCode()}>
              {copied ? <Check aria-hidden="true" /> : <Copy aria-hidden="true" />}{copied ? 'Copied' : 'Copy code'}
            </Button>
            <Button type="button" className="min-h-10" variant="ghost" aria-pressed={reveal} onClick={() => setReveal(!reveal)}>{reveal ? 'Hide code' : 'Show code'}</Button>
          </div>
          <p className="text-xs text-muted-foreground">Expires at {new Date(grant.expires_at).toLocaleTimeString()}. The code clears when you leave setup.</p>
        </div>
        <div className="space-y-2">
          <p className="text-sm">Start the companion if it is stopped, then check for your computer by name.</p>
          <RuntimeSetupCommand command="pdo-local-runtime run" label="start command" />
          <Button type="button" className="min-h-10" variant="outline" onClick={onBack}>Check computers</Button>
        </div>
      </> : enrollmentAvailable ? <Button type="button" className="min-h-10" onClick={() => void generate()} disabled={pending}>
        {pending ? 'Creating code…' : 'Create pairing code'}
      </Button> : <p role="status" className="text-sm text-muted-foreground">
        You can install the companion now. Pairing codes become available when this site's runtime gateway is configured.
      </p>}
      {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
    </section>
  )
}
