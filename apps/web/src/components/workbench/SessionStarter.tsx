'use client'

/**
 * Empty-chat state. Template starter cards (Code Review / Debate / …) are
 * intentionally not shown — owner requirement: "Start a session" only.
 */
export function SessionStarter({ channel: _channel = 'general' }: { channel?: string }) {
  return (
    <div className="mx-auto flex w-full max-w-[var(--shell-composer-max)] flex-col items-center gap-2 py-10 text-center">
      <h2 className="text-lg font-semibold text-foreground">Start a session</h2>
      <p className="text-sm text-muted-foreground">
        Type a message below to begin this conversation.
      </p>
    </div>
  )
}
