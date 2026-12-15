/** Adapted from OpenAgents TerminalCopyButton. See third-party/openagents/local-runtime-setup.json. */
import { useEffect, useState } from 'react'
import { Check, Copy } from 'lucide-react'
import { Button } from '@/components/ui/button'

export function RuntimeSetupCommand({ command, label }: { command: string; label: string }) {
  const [state, setState] = useState<'idle' | 'copied' | 'manual'>('idle')
  useEffect(() => {
    if (state !== 'copied') return
    const timer = window.setTimeout(() => setState('idle'), 2_000)
    return () => window.clearTimeout(timer)
  }, [state])

  async function copy() {
    try {
      await navigator.clipboard.writeText(command)
      setState('copied')
    } catch {
      setState('manual')
    }
  }

  return (
    <div className="rounded-md bg-muted px-3 py-2">
      <div className="flex items-start gap-2">
        <code className="min-w-0 flex-1 select-all break-all py-2 text-xs">{command}</code>
        <Button type="button" variant="ghost" size="sm" className="min-h-10 shrink-0" onClick={() => void copy()}
          aria-label={`Copy ${label}`}>
          {state === 'copied' ? <Check aria-hidden="true" /> : <Copy aria-hidden="true" />}
          <span aria-live="polite">{state === 'copied' ? 'Copied' : 'Copy'}</span>
        </Button>
      </div>
      {state === 'manual' && <p role="status" className="text-xs">Select the command and copy it manually.</p>}
    </div>
  )
}
