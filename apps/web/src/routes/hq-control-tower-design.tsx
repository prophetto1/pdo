'use client'

/**
 * Public design surface for the HQ control-tower UI.
 * Demo states via ?state=no-repo | return | room
 *
 * Friction rule: system remembers theater; recovery is a banner, not a wall.
 * Room bar (CONTRACTS): multi-chat · attachments · plans · Call/presence · docks
 * — shown here as the product shape; live workbench wires AI Elements for real I/O.
 */

import { useMemo, useState } from 'react'
import { useSearchParams } from 'react-router'

import {
  buildControlTowerViewModel,
  composerScopeChips,
  parseDemoState,
  primaryHarness,
  type HqActor,
  type HqDemoState,
} from '@/lib/hq-control-tower-ui'
import { cn } from '@/lib/cn'

function stateHref(state: HqDemoState) {
  return `/__design/hq-control-tower?state=${state}`
}

function ActorRow({
  actor,
  sticky,
}: {
  actor: HqActor
  sticky: boolean
}) {
  const primary = primaryHarness(actor)
  const online = actor.harnesses.some(
    (h) => h.status === 'online' || h.status === 'busy',
  )

  return (
    <div
      className={cn(
        'rounded-lg border px-2.5 py-2 transition-colors',
        sticky
          ? 'border-emerald-500/40 bg-emerald-500/10'
          : 'border-border/60 bg-card/80 hover:bg-muted/40',
      )}
      data-actor-id={actor.actorId}
      data-testid="hq-actor-row"
    >
      <div className="flex items-center gap-2">
        <span
          aria-hidden
          className={cn(
            'size-2 shrink-0 rounded-full',
            online ? 'bg-emerald-500' : 'bg-muted-foreground/40',
          )}
          title={online ? 'online' : 'offline'}
        />
        <div className="min-w-0 flex-1">
          <div className="truncate text-sm font-semibold text-foreground">
            {actor.label}
          </div>
          <div className="text-[11px] text-muted-foreground">{actor.role}</div>
        </div>
        {sticky ? (
          <span className="rounded bg-emerald-500/20 px-1.5 py-0.5 text-[10px] font-medium text-emerald-700 dark:text-emerald-300">
            To:
          </span>
        ) : null}
      </div>
      <div
        className="mt-1.5 flex flex-wrap gap-1"
        data-testid="hq-actor-harnesses"
      >
        {actor.harnesses.map((h) => (
          <span
            className={cn(
              'inline-flex items-center gap-1 rounded-md border px-1.5 py-0.5 text-[10px]',
              h.primary
                ? 'border-primary/30 bg-primary/10 text-foreground'
                : 'border-border/70 bg-muted/50 text-muted-foreground',
            )}
            data-harness-profile={h.profile}
            key={h.profile}
          >
            <span
              className={cn(
                'size-1.5 rounded-full',
                h.status === 'online'
                  ? 'bg-emerald-500'
                  : h.status === 'busy'
                    ? 'bg-amber-400'
                    : 'bg-muted-foreground/40',
              )}
            />
            <span className="whitespace-nowrap">{h.label}</span>
            {h.primary ? (
              <span className="opacity-70" title="primary harness">
                ★
              </span>
            ) : null}
          </span>
        ))}
        {!primary ? (
          <span className="text-[10px] text-muted-foreground">No harness</span>
        ) : null}
      </div>
    </div>
  )
}

function RoomBarStrip() {
  return (
    <div
      className="flex flex-wrap items-center gap-1.5 border-b border-white/5 px-3 py-1.5"
      data-testid="hq-room-bar"
    >
      <span className="mr-1 text-[10px] font-semibold uppercase tracking-wider text-muted-foreground">
        Room bar
      </span>
      {(
        [
          ['multi-chat', 'Multi-chat'],
          ['attachments', 'Attachments'],
          ['plans', 'Plans'],
          ['call-presence', 'Call · presence'],
          ['docks', 'Boards · docks'],
        ] as const
      ).map(([id, label]) => (
        <span
          className="rounded-full border border-emerald-500/25 bg-emerald-500/10 px-2 py-0.5 text-[10px] font-medium text-emerald-200/90"
          data-room-bar-item={id}
          key={id}
        >
          {label}
        </span>
      ))}
      <span className="ml-auto text-[10px] text-muted-foreground">
        AI Elements · live workbench
      </span>
    </div>
  )
}

export default function HqControlTowerDesignPage() {
  const [searchParams] = useSearchParams()
  const state = parseDemoState(searchParams.get('state'))
  const [dockOpen, setDockOpen] = useState(
    () => state === 'room' || state === 'return',
  )

  const vm = useMemo(
    () => buildControlTowerViewModel(state, { runtimeDockOpen: dockOpen }),
    [dockOpen, state],
  )

  const chips = composerScopeChips({
    repositoryLabel: vm.repository?.label ?? null,
    roomTitle: vm.roomTitle,
    stickyTo: vm.stickyTo,
  })

  const showRoom = vm.showRoomStage

  return (
    <div
      className="pdo-app-shell flex h-screen flex-col overflow-hidden bg-[var(--shell-canvas,oklch(0.12_0_0))] text-foreground"
      data-demo-state={state}
      data-repo-quiet={vm.repoIsQuietStatus ? '1' : '0'}
      data-shell-layout="sidebar"
      data-testid="hq-control-tower"
    >
      <header
        className="flex h-11 shrink-0 items-center gap-3 border-b border-white/5 px-3"
        data-testid="hq-top-bar"
      >
        <div className="text-sm font-semibold tracking-tight">PO Headquarters</div>
        <div
          className={cn(
            'flex items-center gap-1.5 rounded-md border px-2.5 py-1',
            vm.repoIsQuietStatus
              ? 'border-white/10 bg-white/5'
              : 'border-amber-500/30 bg-amber-500/10',
          )}
          data-testid="hq-repo-control"
        >
          <span className="text-[10px] font-medium uppercase tracking-wider text-muted-foreground">
            Repo
          </span>
          {vm.repository ? (
            <span className="text-sm font-medium">{vm.repository.label}</span>
          ) : (
            <span className="text-sm font-medium text-amber-300">Not bound</span>
          )}
          {vm.repository ? (
            <span className="hidden font-mono text-[11px] text-muted-foreground sm:inline">
              {vm.repository.path}
            </span>
          ) : null}
        </div>
        {vm.roomTitle ? (
          <div className="min-w-0 truncate text-sm text-muted-foreground">
            {vm.roomTitle}
          </div>
        ) : null}
        <div className="ml-auto flex items-center gap-1.5">
          {(['no-repo', 'return', 'room'] as const).map((s) => (
            <a
              className={cn(
                'rounded px-2 py-1 text-[11px] font-medium',
                state === s
                  ? 'bg-primary text-primary-foreground'
                  : 'bg-muted text-muted-foreground hover:text-foreground',
              )}
              href={stateHref(s)}
              key={s}
            >
              {s === 'return' ? 'resume' : s}
            </a>
          ))}
        </div>
      </header>

      {vm.mode === 'choose-theater' ? (
        <div
          className="flex shrink-0 items-center gap-3 border-b border-amber-500/20 bg-amber-500/10 px-3 py-2"
          data-testid="hq-choose-theater"
        >
          <p className="min-w-0 flex-1 text-sm text-amber-100/90">
            {vm.emptyTheaterPrompt}
          </p>
          <a
            className="shrink-0 rounded-md bg-primary px-3 py-1.5 text-xs font-medium text-primary-foreground"
            href={stateHref('return')}
          >
            Use last theater (JWC)
          </a>
        </div>
      ) : null}

      <RoomBarStrip />

      <div className="pdo-app-shell-body flex min-h-0 min-w-0 flex-1">
        <aside
          className="flex w-[248px] shrink-0 flex-col border-r border-white/5 bg-[oklch(0.105_0_0)] px-2 py-3"
          data-testid="hq-left-rail"
        >
          <div className="mb-3 px-1">
            <div
              className="w-full rounded-lg border border-white/10 bg-white/[0.04] px-2.5 py-2 text-left text-sm"
              data-testid="hq-repo-control-rail"
            >
              <div className="text-[10px] font-medium uppercase tracking-wider text-muted-foreground">
                {vm.repoIsQuietStatus ? 'Theater (auto)' : 'Repository'}
              </div>
              <div className="mt-0.5 font-semibold">
                {vm.repository?.label ?? 'None — recovery only'}
              </div>
            </div>
          </div>

          <button
            className="mb-2 w-full rounded-md bg-primary px-2.5 py-2 text-left text-sm font-medium text-primary-foreground disabled:cursor-not-allowed disabled:bg-white/10 disabled:text-muted-foreground"
            disabled={!vm.repository}
            type="button"
          >
            New room
          </button>

          <div className="mb-1 px-2 text-[10px] font-semibold uppercase tracking-wider text-muted-foreground">
            Search
          </div>
          <div className="mb-3 rounded-md border border-dashed border-border/60 px-2.5 py-2 text-xs text-muted-foreground">
            Command palette
          </div>

          <div
            className="mb-1 px-2 text-[10px] font-semibold uppercase tracking-wider text-muted-foreground"
            data-testid="hq-recent-rooms-label"
          >
            Recent rooms
          </div>
          <div
            className="flex min-h-0 flex-1 flex-col gap-1 overflow-y-auto"
            data-testid="hq-recent-rooms"
          >
            {vm.mode === 'choose-theater' ? (
              <p className="px-2 py-2 text-xs leading-relaxed text-muted-foreground">
                Recent rooms appear after a theater is bound (usually automatic).
              </p>
            ) : vm.recentRooms.length === 0 ? (
              <p className="px-2 py-2 text-xs text-muted-foreground">No recent rooms</p>
            ) : (
              vm.recentRooms.map((room) => (
                <div
                  className={cn(
                    'rounded-md px-2.5 py-2 text-sm hover:bg-muted/50',
                    room.id === vm.preferredRoomId && 'bg-white/5 ring-1 ring-[color:var(--effect-hairline-ring)]',
                  )}
                  data-testid="hq-recent-room"
                  key={room.id}
                >
                  <div className="truncate font-medium">{room.title}</div>
                  <div className="text-[11px] text-muted-foreground">{room.updatedLabel}</div>
                </div>
              ))
            )}
          </div>

          <div className="mt-auto border-t border-border/40 pt-3">
            <div className="px-2 text-[10px] font-semibold uppercase tracking-wider text-muted-foreground">
              Catalog
            </div>
            <div className="mt-1 space-y-0.5 px-1 text-sm text-muted-foreground">
              <div className="rounded px-2 py-1.5">Library</div>
              <div className="rounded px-2 py-1.5">Projects</div>
            </div>
          </div>
        </aside>

        <div className="flex min-h-0 min-w-0 flex-1 flex-col p-[10px] pt-2">
          <div
            className="pdo-app-shell-stage flex min-h-0 flex-1 overflow-hidden rounded-[14px] border border-white/10 bg-[oklch(0.145_0_0)]"
            data-testid="hq-stage"
          >
            {vm.mode === 'choose-theater' && !showRoom ? (
              <div
                className="flex flex-1 flex-col items-center justify-center gap-3 p-8"
                data-testid="hq-recovery-stage"
              >
                <p className="text-xs font-medium uppercase tracking-wider text-muted-foreground">
                  Recovery only
                </p>
                <h1 className="max-w-md text-center text-xl font-semibold tracking-tight">
                  You are not stuck on a picker wall
                </h1>
                <p className="max-w-sm text-center text-sm text-muted-foreground">
                  Normal open resumes last theater and room. This state is rare — only when nothing
                  is bound yet.
                </p>
                <a
                  className="rounded-md bg-primary px-4 py-2 text-sm font-medium text-primary-foreground"
                  href={stateHref('return')}
                >
                  Resume last work
                </a>
              </div>
            ) : !showRoom ? (
              <div
                className="flex flex-1 flex-col items-center justify-center gap-3 p-8"
                data-testid="hq-return-to-work"
              >
                <p className="text-xs font-medium uppercase tracking-wider text-muted-foreground">
                  Resume
                </p>
                <h1 className="text-2xl font-semibold tracking-tight">
                  {vm.repository?.label} · pick a room
                </h1>
                <p className="max-w-md text-center text-sm text-muted-foreground">
                  Theater is already bound. Open Recent or start a new room — no repo ceremony.
                </p>
              </div>
            ) : (
              <>
                <aside
                  className="flex w-[260px] shrink-0 flex-col border-r border-border/60"
                  data-testid="hq-people"
                >
                  <div className="flex h-11 items-center border-b border-border/50 px-3">
                    <div>
                      <div className="text-sm font-semibold">People</div>
                      <div className="text-[11px] text-muted-foreground">
                        Actors · Call · presence
                      </div>
                    </div>
                  </div>
                  <div className="flex flex-1 flex-col gap-2 overflow-y-auto p-2">
                    {vm.actors.map((actor) => (
                      <ActorRow
                        actor={actor}
                        key={actor.actorId}
                        sticky={vm.stickyTo.includes(actor.label)}
                      />
                    ))}
                  </div>
                </aside>

                <section
                  className="flex min-w-0 flex-1 flex-col"
                  data-testid="hq-chat"
                >
                  <div className="flex h-11 items-center border-b border-border/50 px-3">
                    <div className="text-sm font-semibold">{vm.roomTitle}</div>
                    <div className="ml-3 flex gap-1" data-testid="hq-room-bar-inline">
                      <span className="rounded bg-muted/50 px-1.5 py-0.5 text-[10px] text-muted-foreground">
                        Multi-chat
                      </span>
                      <span className="rounded bg-muted/50 px-1.5 py-0.5 text-[10px] text-muted-foreground">
                        Attachments
                      </span>
                      <span className="rounded bg-muted/50 px-1.5 py-0.5 text-[10px] text-muted-foreground">
                        Plans
                      </span>
                    </div>
                    <button
                      className="ml-auto rounded-md border border-border/70 px-2 py-1 text-[11px] text-muted-foreground hover:text-foreground"
                      data-testid="hq-runtime-dock-toggle"
                      onClick={() => setDockOpen((o) => !o)}
                      type="button"
                    >
                      {dockOpen ? 'Hide runtime' : 'Show runtime'}
                    </button>
                  </div>
                  <div className="flex flex-1 flex-col gap-3 overflow-y-auto p-4">
                    <div className="rounded-lg bg-muted/40 px-3 py-2 text-sm text-muted-foreground">
                      General entered via Codex (primary harness) — Call · presence.
                    </div>
                    <div
                      className="max-w-[85%] rounded-lg border border-border/50 bg-background px-3 py-2 text-sm"
                      data-testid="hq-demo-plan-card"
                    >
                      <div className="mb-1 text-[11px] font-medium text-muted-foreground">
                        Plan · AI Elements
                      </div>
                      Room bar plan surface — live workbench uses{' '}
                      <code className="text-xs">ai-elements/plan</code>.
                    </div>
                    <div className="max-w-[85%] rounded-lg border border-border/50 bg-background px-3 py-2 text-sm">
                      <div className="mb-1 text-[11px] font-medium text-muted-foreground">
                        You → @General
                      </div>
                      Resume landed here with theater already bound. Attachments via PromptInput.
                      <div
                        className="mt-2 flex items-center gap-2 rounded border border-dashed border-border/60 px-2 py-1.5 text-[11px] text-muted-foreground"
                        data-testid="hq-demo-attachment"
                      >
                        📎 screenshot.png · attachment chip
                      </div>
                    </div>
                    <div className="ml-auto max-w-[85%] rounded-lg bg-primary/15 px-3 py-2 text-sm">
                      <div className="mb-1 text-[11px] font-medium text-muted-foreground">
                        General · Codex ★
                      </div>
                      Harness stays under the actor — not a second person row.
                    </div>
                  </div>
                  <div
                    className="border-t border-border/50 p-3"
                    data-testid="hq-composer"
                  >
                    <div
                      className="mb-2 flex flex-wrap gap-1.5"
                      data-testid="hq-composer-scope"
                    >
                      <span className="rounded-full border border-border/70 bg-muted/40 px-2 py-0.5 text-[11px]">
                        Repo · {chips.repo}
                      </span>
                      <span className="rounded-full border border-border/70 bg-muted/40 px-2 py-0.5 text-[11px]">
                        Room · {chips.room}
                      </span>
                      <span className="rounded-full border border-emerald-500/30 bg-emerald-500/10 px-2 py-0.5 text-[11px]">
                        To: · {chips.to}
                      </span>
                    </div>
                    <div className="flex gap-2">
                      <div className="min-h-[40px] flex-1 rounded-md border border-border/70 bg-background px-3 py-2 text-sm text-muted-foreground">
                        Message the room… (PromptInput in live workbench)
                      </div>
                      <button
                        className="rounded-md bg-primary px-4 text-sm font-medium text-primary-foreground"
                        type="button"
                      >
                        Send
                      </button>
                    </div>
                  </div>
                </section>

                {dockOpen ? (
                  <aside
                    className="flex w-[240px] shrink-0 flex-col border-l border-border/60 bg-muted/20"
                    data-testid="hq-runtime-dock"
                  >
                    <div className="flex h-11 items-center border-b border-border/50 px-3">
                      <div className="text-sm font-semibold">Runtime · docks</div>
                    </div>
                    <div className="space-y-2 p-3 text-xs">
                      <div className="rounded-md border border-border/50 bg-background p-2">
                        <div className="font-medium">General · Codex</div>
                        <div className="mt-1 text-muted-foreground">cwd C:\Work\jwc · streaming</div>
                      </div>
                      <div
                        className="rounded-md border border-border/50 bg-background p-2"
                        data-testid="hq-demo-board-dock"
                      >
                        <div className="font-medium">Board · Jobs</div>
                        <div className="mt-1 text-muted-foreground">
                          Live: BoardDock · JobsDock
                        </div>
                      </div>
                    </div>
                  </aside>
                ) : (
                  <div
                    className="flex w-9 shrink-0 flex-col items-center border-l border-border/60 py-3"
                    data-testid="hq-runtime-dock-collapsed"
                  >
                    <span className="rotate-90 whitespace-nowrap text-[10px] font-medium uppercase tracking-wider text-muted-foreground">
                      Runtime
                    </span>
                  </div>
                )}
              </>
            )}
          </div>
        </div>
      </div>
    </div>
  )
}
