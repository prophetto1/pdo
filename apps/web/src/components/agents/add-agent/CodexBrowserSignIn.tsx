// Adapted from OpenAgents BrowserAgentLogin and useRuntimeDetection.
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useEffect, useRef, useState } from 'react'

import { Snippet, SnippetAddon, SnippetCopyButton, SnippetInput } from '@/components/ai-elements/snippet'
import { Button } from '@/components/ui/button'
import { Spinner } from '@/components/ui/spinner'
import {
  cancelCodexSetupSignIn, codexSetupAccountKey, getCodexSetupAccount, startCodexSetupSignIn,
  type CodexSetupAccount, type ExecutionScope,
} from '@/lib/agent-capabilities-api'
import { errorMessage } from '@/lib/pdo-api'

const deviceSignInUrl = 'https://auth.openai.com/codex/device'

function safeSignInUrl(value: string | null | undefined) {
  if (!value) return undefined
  if (value === deviceSignInUrl) return value
  try {
    const url = new URL(value)
    if (url.origin === 'https://auth.openai.com' && url.pathname === '/oauth/authorize' && !url.username && !url.password) return value
  } catch {
    // A malformed reply cannot open a browser link.
  }
  return undefined
}

function pendingSignIn(account?: CodexSetupAccount) {
  const attempt = account?.sign_in
  return attempt?.state === 'starting' || attempt?.state === 'waiting' ? attempt : undefined
}

export function useCodexSetupAccount(scope: ExecutionScope, enabled: boolean) {
  return useQuery({
    queryKey: codexSetupAccountKey(scope),
    queryFn: ({ signal }) => getCodexSetupAccount(scope, signal),
    enabled, retry: false, staleTime: 0, gcTime: 0,
    refetchInterval: query => pendingSignIn(query.state.data) ? 1_500 : false,
  })
}

export function CodexBrowserSignIn({ account, scope }: {
  account: ReturnType<typeof useCodexSetupAccount>
  scope: ExecutionScope
}) {
  const client = useQueryClient()
  const key = codexSetupAccountKey(scope)
  const attempt = pendingSignIn(account.data)
  const activeId = useRef<string | undefined>(undefined)
  const mounted = useRef(false)
  const [copyStatus, setCopyStatus] = useState('')
  const { viewerId, organizationPublicId, projectPublicId } = scope

  useEffect(() => {
    activeId.current = attempt?.id
    setCopyStatus('')
  }, [attempt?.id])
  useEffect(() => {
    mounted.current = true
    return () => {
      mounted.current = false
      const id = activeId.current
      if (id) {
        const owner = { viewerId, organizationPublicId, projectPublicId }
        void cancelCodexSetupSignIn(owner, id)
          .then(view => client.setQueryData<CodexSetupAccount>(codexSetupAccountKey(owner), current =>
            current?.sign_in?.id === id ? view : current))
          .catch(() => undefined)
      }
    }
  }, [client, viewerId, organizationPublicId, projectPublicId])

  const start = useMutation({
    mutationFn: (method: 'browser' | 'device_code') => startCodexSetupSignIn(scope, method),
    onSuccess: (view) => {
      const started = pendingSignIn(view)
      if (!mounted.current && started) {
        void cancelCodexSetupSignIn(scope, started.id).catch(() => undefined)
        return
      }
      activeId.current = started?.id
      client.setQueryData(key, view)
    },
  })
  const cancel = useMutation({
    mutationFn: (id: string) => cancelCodexSetupSignIn(scope, id),
    onSuccess: (view) => client.setQueryData(key, view),
  })

  if (account.isPending && !account.data) {
    return <p role="status" className="flex items-center gap-2 text-sm"><Spinner />Checking Codex account…</p>
  }
  if (account.data?.state === 'install_required') {
    return <div className="grid gap-2 text-sm">
      <p>Install Codex CLI on this computer, then select Recheck.</p>
      <a className="w-fit underline underline-offset-4" href="https://developers.openai.com/codex/cli/" target="_blank" rel="noreferrer">
        Codex install guide
      </a>
    </div>
  }
  if (!attempt && (account.isError || account.data?.state === 'unavailable')) {
    return <p role="status" className="text-sm">Couldn’t check the Codex account. Select Recheck to try again.</p>
  }
  if (!account.isError && account.data?.state === 'authenticated') {
    return <p role="status" className="text-sm">Signed in to Codex</p>
  }

  const signInUrl = safeSignInUrl(attempt?.verification_url)
  const code = signInUrl === deviceSignInUrl ? attempt?.user_code : null
  const failed = account.data?.sign_in?.state === 'failed'
  const signInError = start.error ?? cancel.error
  return (
    <div aria-label="Codex sign-in" className="grid gap-3 text-sm">
      {signInError && <p role="alert" className="text-destructive">{errorMessage(signInError)}</p>}
      {attempt ? <>
        {signInUrl ? <>
          {code && <>
            <p>Open the Codex sign-in page and enter this code.</p>
            <Snippet code={code} className="max-w-52">
              <SnippetInput aria-label="Codex device code" />
              <SnippetAddon align="inline-end">
                <SnippetCopyButton type="button" title="Copy device code" aria-label="Copy device code"
                  onCopy={() => setCopyStatus('Device code copied.')}
                  onError={() => setCopyStatus('Clipboard unavailable. Select the code to copy it.')} />
              </SnippetAddon>
            </Snippet>
            {copyStatus && <p role="status">{copyStatus}</p>}
          </>}
          <Button asChild className="w-fit" size="sm">
            <a href={signInUrl} rel="noreferrer" target="_blank">Open Codex sign-in</a>
          </Button>
          <p role="status" className="text-muted-foreground">Waiting for sign-in to finish…</p>
        </> : <p role="status" className="flex items-center gap-2"><Spinner />Starting Codex sign-in…</p>}
        <Button className="w-fit" disabled={cancel.isPending} onClick={() => cancel.mutate(attempt.id)} size="sm" type="button" variant="outline">
          Cancel sign-in
        </Button>
      </> : <>
        <p role="status">{failed ? 'Codex sign-in didn’t complete. Try again or sign in from a terminal.' : 'Sign in to use your Codex account.'}</p>
        <Button className="w-fit" disabled={start.isPending || account.isFetching} onClick={() => start.mutate('browser')} size="sm" type="button">
          {start.isPending ? 'Starting sign-in…' : 'Sign in to Codex'}
        </Button>
        <details className="text-muted-foreground">
          <summary className="cursor-pointer">Other sign-in options</summary>
          <Button className="mt-2 w-fit" disabled={start.isPending || account.isFetching} onClick={() => start.mutate('device_code')} size="sm" type="button" variant="outline">
            Use a device code
          </Button>
          <p className="pt-2">Run <code>codex login</code> on this computer, then select Recheck.</p>
        </details>
      </>}
    </div>
  )
}
