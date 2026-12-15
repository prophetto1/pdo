# OpenAgents routines — reference import

This directory is a raw source intake, not an integrated PDO feature.

Upstream:

  https://github.com/openagents-org/openagents
  commit 4d8890c382ae0951ee29090ace8d292232099a3c
  license Apache-2.0 (see ../LICENSE.Apache-2.0)

Files:

  frontend/   OpenAgents routines UI and hooks
  backend/    OpenAgents routines router

What routines are:

A routine is a durable, recurring task owned by an agent. It has a name,
instructions, an owner agent, a daily or interval schedule, a next-run time,
active/paused state, and a run history. A routine can be run immediately,
paused, resumed, edited, or cancelled. Runs happen without a human sending the
message each time.

This is different from PDO's existing per-message schedule, which schedules one
chat prompt. Routines are project-level and survive beyond a single chat.

Why this is only a reference import:

OpenAgents routines are workspace/channel scoped. PDO needs project and project
agent scope. PDO already has a schedule store and runner, but it does not have
project routine records or run history. The frontend also depends on OpenAgents
workspace context, API client, i18n, agent presence, and UI primitives.

Intended PDO shape:

  project_routines
  project_routine_runs

  GET    /api/o/{org}/projects/{project}/routines
  POST   /api/o/{org}/projects/{project}/routines
  PATCH  /api/o/{org}/projects/{project}/routines/{id}
  DELETE /api/o/{org}/projects/{project}/routines/{id}
  POST   /api/o/{org}/projects/{project}/routines/{id}/run
  GET    /api/o/{org}/projects/{project}/routines/{id}/runs

  /o/:organizationPublicId/p/:projectPublicId/routines

PDO adaptations required:

  - project scope instead of workspace scope
  - owner is a project agent public id
  - runs dispatch into the project room/thread
  - use the existing schedule runner, but add routine run history
  - use PDO shadcn components and PDO design tokens
  - do not copy OpenAgents workspace stores, i18n, or API client
  - keep per-message schedules separate

Source hashes and mapping are in `source-map.json`.
