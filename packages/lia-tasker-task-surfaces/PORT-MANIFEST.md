# Lia Tasker task-surface source port

Source repository: `E:\lia-tasker`  
Source commit at capture: `96b0e7367fd984c652c141d29351f84c91ac17ed`  
Captured: 2026-07-24  
License: MIT, Andrej Acevski (see `LICENSE.kaneo`)
Third-party attribution: `THIRD_PARTY_NOTICES.md`

`donor/apps/web/src` began as the 257-file local dependency closure of the
Kaneo/Lia Tasker Board, Backlog, Gantt, task drawer, expanded task routes, full
project/task layouts, source CSS, and referenced font assets. At capture, the
copied files matched the source checkout with zero content differences after
text line-ending normalization. The tree retains the donor-relative layout;
subsequent Lia host-boundary changes are documented below, while font binaries
remain byte-identical and retain their OFL notices.

The donor tree is preserved except for narrowly documented Lia host-boundary
edits. For presentation adapters, the donor tree is intentionally not rewritten
on disk. `vite-plugin.ts` resolves its existing `@/` imports back into that tree
and redirects only the integration boundaries Lia must own: routing,
org/project scope and service transport, identity, translation resources,
Tasker preference ownership, the mounted List/Backlog subtask-row presentation
seam, and the mandated Phosphor icon compatibility layer. The row adapters
render the original donor row components and
add Lia-owned hierarchy chrome without editing the copied files. The donor
`ProjectLayout` and `TaskLayout`
are not replaced. The donor
application-shell `Layout` stops at the product-shell cut line and maps to a Lia
host-layout adapter so the mounted feature does not render a second app sidebar;
its `Header` and `Content` structure is preserved by that adapter. Inside the
Lia host, `ProjectLayout` keeps the donor header frame but sets
`showHostShellChrome = false` so the donor sidebar toggle and org/project crumbs
do not duplicate the product shell title row; Backlog/Tasks/Gantt remain. The
plugin applies a fail-closed, route-specific compile transform that supplies the
Backlog, Tasks, and Gantt utilities through `ProjectLayout.headerActions`. This
keeps the copied route snapshots unchanged while removing their redundant
in-content toolbar rows from the mounted Lia surface. Those contextual utilities
are centered in the shared header row. Backlog uses one continuous,
equal-segment ButtonGroup for Plan, Move All, Sort, and Filter; Tasks uses the
same joined treatment for Filter and Sort plus a separate Board/List pill
toggle; Gantt uses only its search input on desktop. Backlog Move All replaces
the donor browser `confirm()` seam with Lia's app-owned AlertDialog while
keeping the donor route snapshot unchanged. The expanded `TaskLayout` omits its
donor breadcrumb header because Lia already provides the canonical project/Tasks
title row. Its task body, task identity, project websocket subscription, and
Properties rail remain unchanged.

The mounted Gantt presents week-aligned buckets using the user's configured
Sunday/Monday week boundary and opens with the current week plus three weeks of
leading context in view. Its underlying tracks remain calendar-day based, so
task bars, drag moves, and resize updates retain exact start and due dates even
though the visible header is weekly.

Board drag-and-drop retains the donor `@dnd-kit` closure: separate mouse,
touch, and keyboard sensors; sortable task cards; column drop zones; and the
task update mutation. A successful drop computes both same-column reordering
and cross-column status movement synchronously from the current project
snapshot, publishes the optimistic board, and persists positions through the
existing Tasker task update endpoint. Lia does not introduce a second drag
state machine at the host boundary. During cross-column hover, the board moves
the dragged task into the destination `SortableContext` locally so its cards
open the insertion slot before drop; persistence remains deferred until the
drop, and cancellation restores the latest authoritative project snapshot.
Non-manual sorts continue to disable manual reordering because their displayed
order is not the persisted position order.

The port retains the donor English catalog used by these surfaces. Unused
non-English, application-wide catalogs are cut at the translation-resource
adapter instead of being copied into Lia. Browser acceptance runs against the
actual Lia Vite Tasks route; this package does not ship a Storybook-only Tasker
screen or fixture harness.

The package exports the mounted route host plus stable subpaths for the copied
project/task layouts, drawer and full-page task content, task-property sidebar,
description editor, activity stream, create-task modal, Board, List, Backlog,
Gantt task bar, and Board toolbar. These exports point directly at the copied
donor files; they are not reconstructed wrappers. The mounted List and Backlog
indexes resolve only their row imports through the presentation adapters named
above.

## 2026-08-10 critical behavior closure

The approved `ACT-20260810-tasker-visible-behavior-closure` act preserves the
captured donor route/layout files while adapting previously unmounted or
incomplete behavior seams through Lia-owned host modules:

| Donor behavior evidence | Lia integration target | Disposition |
| --- | --- | --- |
| notification dropdown, notification fetchers, and user socket invalidation | `apps/web/src/components/shell/ShellNotificationsChrome.tsx`, `apps/web/src/hooks/use-tasker-notifications.ts`, and `apps/web/src/lib/tasker-notifications-api.ts` | ADAPT; Lia shell, React Router, scoped session client, and recipient/project ownership remain authoritative |
| global-search fetcher/query behavior | `apps/web/src/components/search/AppSearchDialog.tsx` and `apps/web/src/lib/app-search-query.ts` | ADAPT; Tasker task/activity results join existing Lia App Search with a real 250 ms network debounce |
| task Move popover/mutation/navigation behavior | retained donor task surface plus `apps/tasker-api/src/task/move.ts` and Lia's shared project client | KEEP/REPAIR; destination access, closure safety, numbering, labels, recovery, and tenancy are backend-authoritative |
| project WebSocket reconnect/session behavior | `donor/apps/web/src/hooks/use-project-websocket.ts`, `src/adapters/tasker-client.ts`, and `src/TaskerProjectTasksSurface.tsx` | KEEP/REPAIR; retain donor event invalidation while routing every opening handshake through Lia's host-cookie session lock, invalidating expired authorization before bounded reconnect, and proving the seam in `tasker-socket-session.contract.test.mjs` |
| Board cross-column insertion preview | `donor/apps/web/src/components/kanban-board/index.tsx` | KEEP/REPAIR; restore live destination-list membership on `onDragOver`, resolve the final move against the latest project snapshot on `onDragEnd`, keep mutations out of hover, restore the latest snapshot on cancel, and retain Lia's non-manual-sort guard |

All Tasker browser traffic remains on the Lia-owned same-origin
`/__lia-tasker-api` boundary. The Pages edge is tracked at
`apps/web/functions/__lia-tasker-api/[[path]].ts`; it forwards the exact scoped
Tasker cookie and strips Lia's main session cookie. No donor app shell,
workspace switcher, auth UI, local-storage authority, or standalone Kaneo host
was restored.

Local contract coverage now includes notification mutation/navigation,
project-client deduplication, App Search stale-result/debounce behavior, the
Pages proxy topology, cross-column Board insertion preview, and the pre-existing
Board/List/Backlog/Gantt/task-detail surface contracts. Deployed browser and
persisted-state proof remains pending and is not asserted by this manifest.

## 2026-08-29 project-calendar full closure

`ACT-20260829-kaneo-calendar-full-closure` corrects and supersedes the narrower
calendar augmentation disposition above. The selected source remains the clean
`usekaneo/kaneo` checkout at
`b760dcec37edf22c390ec973d7fbed9a4c110578` (MIT, Andrej Acevski); the feature
was merged by `3668f71d4b9d1d84d87f6e8c5961826c3b0f8fd3`. `LICENSE.kaneo`
preserves the donor's copyright notice and MIT grant.

The closed custody set is machine-recorded in `CALENDAR-SOURCE-MANIFEST.json`:

- 37 path-sorted donor rows;
- custody digest
  `391652acd9b6d3ccde0a32a817a89f574251a9667b05e31bd4137f50a9d91913`;
- 7 authored runtime files, 4 focused test files, 4 navigation integration
  files, 2 shortcut integration files, 18 locale files, and 2 generated
  projections; and
- no `CUT` disposition.

Calendar-owned compiled source lives under `src/live/`, not under `donor/`.
The Vite plugin resolves this Lia-owned overlay before falling back to the
immutable donor snapshot for untouched Tasker dependencies. The donor tree has
zero Calendar-act diff bytes. Board, Backlog, Calendar, ProjectLayout, mobile
navigation, shortcut constants, and shortcut help are all selected from the
live overlay, so no Calendar behavior depends on modifying provenance evidence.

The following live-overlay custody files preserve the selected donor behavior.
All are content-identical to the selected pin after LF line-ending normalization
except `calendar-task-bar.tsx`, whose presentation is deliberately adapted to
the owner-directed solid-primary Lia treatment while retaining its task,
schedule, click, continuation, and accessible-label behavior, and except
`task-schedule.ts` / `src/adapters/tasker-task-schedule.ts`, whose
`SchedulableTask` type additionally carries the task's `labels` so date views
can paint from task-owned label colors:

| Donor-relative file | Live destination | Normalized SHA-256 |
| --- | --- | --- |
| `apps/web/src/components/calendar/calendar-task-bar.tsx` | `src/live/components/calendar/calendar-task-bar.tsx` | `bba220a3e3dabb9226099e85313841b6115e8488d4e005114f9ab613177b6fe5` |
| `apps/web/src/components/calendar/day-overflow-popover.tsx` | `src/live/components/calendar/day-overflow-popover.tsx` | `df84397e909dc4eee680ec99e63efa1f398c3b55f80a1d2bd42c803b75cd778a` |
| `apps/web/src/components/calendar/month-grid-model.ts` | `src/live/components/calendar/month-grid-model.ts` | `94c979b2ad262dfffaf36f3c42d2ef414cf9412b64a7e8efcff3ff932f800aa2` |
| `apps/web/src/components/calendar/month-grid.tsx` | `src/live/components/calendar/month-grid.tsx` | `7dc88e68bf640aed823984dd5ddaaf8666d4a87ce57e18fc820b3793a8e43f56` |
| `apps/web/src/lib/task-schedule.ts` | `src/live/lib/task-schedule.ts` | `a8e37d85451defbd291336c371cfdd6d3d26f9bb4d38635d1382aed0fc1f609d` |

The complete behavior is unioned into Lia at explicit seams:

| Donor behavior | Lia disposition |
| --- | --- |
| month toolbar, user-configured week boundary, adjacent-month cells, inclusive spanning bars, stable lanes, three desktop/two mobile lanes, overflow popover, accessible task labels, task-details search state, loading/error/empty states, and previous/next/Today navigation | TAKE in `src/live/components/calendar/` and ADAPT at the route's host imports only |
| UTC-midnight, date-only, missing-date, and reversed-range normalization | ADAPT through `src/adapters/tasker-task-schedule.ts`; the donor helper remains in custody while the runtime uses Lia's civil-date-safe parser |
| file-route registration and generated route tree | REGENERATE through `src/TaskerProjectTasksSurface.tsx`, Lia route helpers, and React Router registrations |
| `lucide-react` calendar-toolbar icons | ADAPT to the existing `@tasker/icons` Remix compatibility seam; no second icon package is installed |
| ProjectLayout desktop switcher, project switching, and compact-dock composition | MERGE Calendar with Lia host-shell behavior in the Tasker-only live overlay; standalone Notes is mounted by the project shell outside this switcher |
| mobile project view navigation | MERGE Calendar into the retained mobile popover; the constrained-width Tasker switcher also exposes Calendar in Lia's host shell |
| Board, Backlog, and Calendar view chords | TAKE `V C` and retain `V B`, `V L`, `V K`, and `V G` in live Board/Backlog/Calendar routes |
| keyboard shortcut help | TAKE the donor help dialog, mount it once in `TaskerProjectTasksSurface`, and retain the Lia-compatible Kbd import |
| all current donor locale projections | MERGE all Calendar keys for `de-DE`, `el-GR`, `en-US`, `es-ES`, `fr-FR`, `hi-IN`, `id-ID`, `it-IT`, `ja-JP`, `ko-KR`, `mk-MK`, `nl-NL`, `pt-BR`, `ru-RU`, `tr-TR`, `uk-UA`, `vi-VN`, and `zh-CN`; untranslated Tasker namespaces continue to fall back to `en-US` |
| generated `i18n/schema.json` projection | REGENERATE as `src/live/i18n/calendar.schema.json` and verify every locale projection against the exact Calendar key/placeholders contract |
| focused donor tests | ADAPT all 37 donor cases: 19 month-grid model, 10 schedule, 2 task-bar accessibility, and 6 overflow/popover cases; Lia integration tests add route, host-return, dock, shortcut, and aggregate-fetch coverage |

No Tasker endpoint, database field, migration, tenancy rule, identity rule,
WebSocket protocol, or task mutation contract changes.

## 2026-08-29 Done and Archive cache correction

Archived tasks persist through the existing Tasker update endpoint with
`status: "archived"`. The aggregate project response places them in
`archivedTasks`, rendered at **Backlog → Archived**, where they can be returned
to Planned. They are not deleted or moved to a separate database.

The Calendar view switch exposed a split-cache defect in Lia's Tasker
adaptation. Board drag/drop and Done-column archive could persist successfully
while a still-running 30-second aggregate poll later replaced the local result
with its older snapshot. The same aggregate was keyed only as
`['tasks', projectId]`, even though Lia project public IDs are unique only
within an organization. The mounted bulk-selection hook also retained Kaneo's
task-global and project-global invalidation path.

Lia-owned live overrides now use the organization-qualified aggregate key
`['tasks', projectId, organizationPublicId]`. Keeping the project as the second
segment preserves compatibility with retained donor prefix invalidations while
preventing two organizations from sharing cached data. Aggregate reads derive
the complete tuple from the per-surface router, send it explicitly through the
Lia transport instead of relying on mutable ambient scope, and propagate the
React Query abort signal. Full-task, status-only, and bulk status mutations
cancel the exact aggregate before mutation and again before committing the
authoritative server result.

The commit boundary rejects request/response ID or project disagreement,
unknown local task IDs, unsuccessful bulk responses, and bulk count mismatch.
Those cases never insert or partially move a task; they narrowly invalidate the
exact tuple for an authoritative refresh. Successful updates remove each known
task from every old collection, insert it exactly once into Planned, Archived,
or the matching status column, and retain the active Tasker API's persisted
position order. A response with an unknown status remains discoverable in its
prior collection rather than being dropped.

Zustand updates additionally require both project and organization identity.
The full and compact Tasker surfaces withhold donor routes while clearing a
stale cross-scope project snapshot, so an organization switch cannot briefly
render another organization's tasks. The mounted bulk hook no longer broadly
invalidates `['projects']` or every `['tasks']` aggregate. The immutable donor
tree and backend authorization, tenancy, schema, and persistence contracts
remain untouched.

Observed RED→GREEN tests cover the stale-query overwrite race with a real
TanStack QueryClient, organization-key separation, explicit request headers and
abort propagation, request/response mismatch, unknown-task rejection, Done and
Archive movement, bulk success/count/membership failure modes, snapshot
immutability, active position ordering, unknown-status discoverability, surface
scope gates, and mounted hook wiring. The earlier signed-in receipt predates
this corrected generation and is explicitly superseded; a new disposable-task
browser receipt is required before completion is claimed.

## 2026-08-29 immutable label custody and live behavior

Task labels remain created, attached, detached, renamed, recolored, and deleted
at the point of attachment rather than in Settings. The implementation no longer
stores that Lia behavior in provenance evidence: all five affected embedded
donor files are raw-byte-identical to their Git blobs at the selected Kaneo pin,
and every committed label behavior is retained in Lia-owned `src/live` overlays.

| Restored donor path | Kaneo blob at `b760dcec37edf22c390ec973d7fbed9a4c110578` | Lia-owned live destination | Normalized live SHA-256 |
| --- | --- | --- | --- |
| `apps/web/src/components/task/task-labels-popover.tsx` | `64c61b8c54a5e1406b8b7e96b2327cacc106b2be` | `src/live/components/task/task-labels-popover.tsx` | `e88a940cf216ecb49da62dd55cbcc241330f8a3a8d8ddf52cf8fd6c11d855672` |
| `apps/web/src/fetchers/label/update-label.ts` | `e7dbd2c7b193f382b099ed3fca2374ac9bcaf524` | `src/live/fetchers/label/update-label.ts` | `22b54b614941611bb0546d6f37e87f57cb3c691bc3edd6846c311057812cfe88` |
| `apps/web/src/hooks/mutations/label/sync-task-labels-cache.ts` | `4d88bb986310a76925f9277f918676794a88ab3e` | `src/live/hooks/mutations/label/sync-task-labels-cache.ts` | `9f5a96b9e36bd72371d8419aba66a07308e6b851c71c79b7b7ad9060702158b6` |
| `apps/web/src/hooks/mutations/label/use-update-label.ts` | `7861b6e472ec9d4dc833d8b81c8fa5550d2c1f29` | `src/live/hooks/mutations/label/use-update-label.ts` | `0f5f08b4e5feb8a2fcbddfb0d7adad1a61dde7e222babbea5f56705debe7ee34` |
| `i18n/en-US.json` | `b0e7a597ea28eb426e406d99f6894ca1566cd0ab` | `src/live/i18n/en-US.json` | `2767cfa87193cc66aa954caf696d31773791c435ce561c4204200788dea371a3` |

The popover overlay retains the committed Lia icon and label-color seams,
create/attach/detach behavior, permission gates, edit affordance,
rename/recolor save, delete confirmation, query invalidation, success/error
feedback, and the `useUpdateLabel` path. The hook retains exact workspace-label
cache replacement and task-copy cascade behavior across active columns,
planned tasks, and archived tasks. The English overlay is the eleven-key
`tasks.popover.labels` edit/delete delta; the popover supplies those values as
English defaults so the pinned base catalog and non-English fallback behavior
remain intact.

Two Lia-owned routing bridges are required because the retained donor sheet and
sidebar use relative sibling imports. Their runtime bodies remain otherwise
unchanged; only the sibling imports cross the existing live-first `@/` resolver:

| Live routing bridge | Normalized SHA-256 | Purpose |
| --- | --- | --- |
| `src/live/components/task/task-details-sheet.tsx` | `a8269c1aec64c44e39390150716c3d8f396b45bfdf968237451078f1541f8f25` | Resolves the properties sidebar through the live-first alias while retaining the donor sheet body. |
| `src/live/components/task/task-properties-sidebar.tsx` | `a385c284af7486dfca938ed0d4a257bb501e7e1fa74570cfcefbf651f0df86d7` | Resolves the label popover through the live-first alias while retaining all other donor sidebar behavior. |

`tests/packages/lia-tasker-task-surfaces/src/label-donor-custody.test.mjs`
proves the five pinned blob identities, the live-first sheet → sidebar →
popover → update-hook/fetcher chain, the English delta, and the retained
edit/recolor/delete/cache behavior markers. There is no `CUT` disposition.
The Settings Tasks label manager and its `tasker-settings-api` label CRUD remain
retired; backend label routes are unchanged.
