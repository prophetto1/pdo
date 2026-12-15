# OpenAgents source adaptation in PDO

Source: https://github.com/openagents-org/openagents at `4d8890c382ae0951ee29090ace8d292232099a3c`.
Selected file: `workspace/frontend/components/layout/use-thread-view-state.ts` (SHA-256 `ffb7daaba52e6aeaed42f16a81497ed2d8c104920e8db2f444b09ebf1d4510f4`).
The selected workspace frontend source is covered by the upstream Apache License 2.0, reproduced unchanged in LICENSE.Apache-2.0. No nearer license/NOTICE or source-header copyright statement was present in the pinned selected-file closure. No copyright holder is invented here. Launcher MIT source is excluded from this slice.

## December 2, 2026: F1 ephemeral state adaptation

Modified/adapted by PDO in `src/lib/workbench-view-state.ts` and `src/stores/workbench-view-store.ts`. Adapted portions of `useThreadViewState`, `update`, `applyDefault` and width validation: per-key cached state, explicit user choice overriding later defaults, finite width clamping and late callback scoping. This is an adaptation of selected logic, not a copied React hook or proof of upstream production maturity.

PDO changes: key includes viewer, organization, project, parent session and child chat; initial conversation width is 60%; state lives in the existing Zustand dependency. Scoped action lifetimes invalidate delayed writes after clear/reset. Two separate maps own view metadata and non-secret agent-creation drafts. Existing chat draft and ShellUiStore owners remain separate; no parallel collapse store is added.

Excluded: all localStorage reads/writes, live-browser fields, foreign ArtifactReference semantics, donor credentials/runtime setup, global event buses, launcher code and automatic result attention. This slice adds no UI mounts, process execution, authority, resource read or durable store. F2/F4 integration remains unreleased.

The existing PDO chat draft store is retained because it already owns unsent text; only the required parent-session key and its sole production caller are added. The existing reset hub now clears the new maps.

Tests: focused `test:workbench-client-state` covers full scope isolation, manual/default precedence, independent creation drafts, explicit discard, delayed-action invalidation, actual reset hub/query cleanup and absence of browser storage. Source map records exact source/license bytes.

## F2 workspace composition adaptation ? December 2, 2026

Additional Apache-scoped source at the same pinned commit: `app-header.tsx` (`AppHeader` title/action composition), `nav-main.tsx` (`NavItem`/keyed menu rows), `list-panel.tsx` (`ListPanel` retained view), and `app-sidebar.tsx` (`AppSidebar`/`SidebarRailToggle` collapse arrangement). Exact source hashes, symbols and target paths are in `source-map.json`.

PDO modifications: explicit scoped props and current auth/route/store owners replace donor global stores, Next routing and inferred onboarding. Ordinary chat/files remain mounted but hidden/inert across mode changes; privileged forms and live previews unmount. The single sidebar uses the existing shell collapse store. The existing PDO Tabs control substitutes for launcher mode source whose MIT notice provenance is unresolved. Existing resize/controller recovery ownership is retained. No donor Electron privileges, storage, agent identities or service toggles are copied. The retained Apache license is unchanged.

## P1a project Library extension ? December 2, 2026

PDO extended the existing qualified `nav-main.tsx` / `app-sidebar.tsx` adaptation in `PdoContextSidebar.tsx` with an explicit project-only presentation, canonical Library/Customizations/Projects links and the current Computer route. Chat destinations require the chat presentation. The same shell collapse owner is retained. This slice reuses current PDO Library content, queries and upload APIs; no further donor files, launcher code, privileges or stores were copied. The pinned Apache license and earlier provenance remain unchanged.

## F3.1 execution selection extension - December 3, 2026

PDO extended its existing owned creation-draft shape and defensive projection with `expectedExecutionRevision`, paired with the selected server option ID. Both existing form consumers use the common selection fields and revision contract. Create reuses the owned draft's empty defaults; rebind initializes its selection fields from the persisted definition. The scoped in-memory owner and reset lifetime remain unchanged. This is a local PDO extension of the previously qualified state adaptation, with no additional donor source, launcher code, persistence, credentials or runtime authority. The pinned source/license bytes and earlier provenance remain unchanged.

## File inspection results ? December 3, 2026

FE-REUSE-09 adapts the MessageArtifacts keyboard-open card from the pinned workspace frontend. FE-REUSE-10 adapts the selected title, pin and close controls from ArtifactPanel. PDO receives a scoped, typed tool event as a prop, stores pin/follow choices in its existing room view, and reopens the reference through the authorized workspace editor. The accompanying source map identifies both upstream files, hashes, license and PDO targets.

## Project conversations

The Threads row, chat composer toolbar and mobile list/detail transition adapt OpenAgents at `4d8890c382ae0951ee29090ace8d292232099a3c`. PDO binds the list to its organization/project conversation API and preserves its child-room tabs, authenticated room connection, submissions and adjacent tool results. The source map identifies each upstream path, digest, modification and destination. Reused code is covered by the retained Apache License, Version 2.0.

## PDO Local Add Agent

The preset gallery, setup composition, account display, model picker and attended guidance adapt the same pinned OpenAgents revision. PDO resolves the current project, preset readiness and exact execution options, then saves the definition through its existing API. [Source and adaptations](add-agent-setup.json) · [Apache License 2.0](LICENSE.Apache-2.0)
