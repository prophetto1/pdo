# PDO API Engineering Standard

**Status:** active technical standard (owner-approved 2026-12-15)
**Authority:** `governance/STACK.md` — this document is the detailed implementation standard referenced by the technical authority. It is not a substitute for the Constitution, active contracts, or gates.
**Scope:** every HTTP, SSE, WebSocket, file, upload, redirect, and runtime-protocol API operation in Product Development Operations.

Read `docs/api/SLICE-PLAYBOOK.md` before changing routes, request/response models, authorization, persistence, transports, or API clients. Worked examples are linked at the bottom until consolidated under `docs/api/examples/`.

## 1. Single source of truth

1. Each plane's stack-native route/RPC definitions and typed models are its executable source of truth: FastAPI/Pydantic for the Python HTTP plane, protobuf/gRPC for the local-runtime control protocol, and the approved TypeScript schema/contract path for the TypeScript product plane. Pydantic is not a universal requirement across planes. OpenAPI, the generated route manifest, generated client types, and contract listings must be generated from or verified against live code. Do not maintain a second hand-written schema as an independent authority.
2. Every HTTP operation has an explicit request contract, an explicit response model (or an explicitly classified streaming/file/redirect response), an explicit error contract, and an explicit auth/scope contract.
3. OpenAPI, the generated route manifest, generated client types, gRPC descriptors, and contract listings must be generated from or verified against the live application. Do not maintain a second hand-written schema as an independent authority.
4. SSE, WebSocket, NDJSON, file-stream, upload, and redirect protocols have explicit schemas and rules outside OpenAPI. Use typed event models or checked-in JSON Schema/AsyncAPI artifacts; streaming wakeups must not mutate durable state.
5. Generated artifacts are never hand-edited. Regenerate them in the same change as the source contract and let CI detect drift.

## 2. Canonical surface and disposition

Use the canonical organization/project path convention:
`/api/o/{organization_public_id}/projects/{project_public_id}/...`
for project-scoped product operations. Organization-scoped routes use the approved organization path; runtime protocol routes stay under their explicit `/api/runtime/v1` namespace.

Every operation has exactly one disposition in the route ledger:

- `canonical` — current target route.
- `internal` — required runtime, identity, infrastructure, or internal plumbing route.
- `unmigrated` — live old/global route that still has a caller; it must name its replacement route and migration owner.
- `legacy` — zero observed callers across frontend, tests, scripts, runtime/MCP, and external telemetry over a defined period, or an explicit owner-approved break; deletion-ready. It may only be retained for a bounded, recorded drain period.

Do not add a new legacy or global route. Do not label an actively called route `legacy`. Moving a caller requires updating the disposition ledger and, once the last caller is gone, deleting the old route in the same slice or a recorded follow-up slice.

## 3. Authentication, tenancy, and authorization

1. Use one shared authorization and tenancy dependency/policy path for user-session routes. Do not duplicate role checks in handlers when the dependency already enforces them.
2. Role checks are allow-lists; unknown or future roles must fail closed. Write roles are the approved project write allow-list (`owner`, `editor`), not a deny-list.
3. Resolve organization, project, session, and chat scope on the server from authenticated session context and validated path/query identifiers. Never trust body-supplied tenant scope when the route path owns it.
4. Keep explicit, typed auth lanes for runtime bearers, service bearers, platform operators, and public routes. Every exception must be named in the route contract and covered by negative tests.
5. Browser sessions use the approved cookie/CSRF transport. Every cookie/session-authenticated unsafe method (POST/PUT/PATCH/DELETE) requires CSRF protection (token or strict SameSite plus Origin/Referer validation) and an explicit CORS allow-list. Do not add path-prefix security exceptions ad hoc; extend the shared policy deliberately and test it.
6. Never expose whether an out-of-scope resource exists; return the same non-enumerating error as the policy requires.

## 4. Request, response, and errors

1. Request models use Pydantic validation with bounded fields and `extra="forbid"` where the established endpoint pattern uses it. Reject unknown fields rather than silently ignoring them.
2. Response models are attached to routes (`response_model=...`) and must not be `Any` or free-form `dict[str, Any]` unless the operation is explicitly classified as an unbounded external payload.
3. Use one API error envelope with stable machine-readable `code`, human-readable `message`, optional request ID, and the correct HTTP status. Do not mix bare string details, ad-hoc objects, and FastAPI default detail shapes in new work.
4. Preserve existing status codes and machine codes when tightening an endpoint; coordinate any client-visible error-envelope change with the frontend in the same slice or a documented compatibility window.
5. Pagination, filtering, sorting, and list envelopes use the established product convention; do not invent endpoint-local shapes without an approved standard change.

## 5. Service boundaries and persistence

1. Route handlers are thin transport boundaries: validate input, resolve auth/tenancy, call a domain service, and return the declared response.
2. Do not call SQLAlchemy stores, host Git, repository files, PTYs, process launchers, runtime supervisors, or module-global stores directly from route handlers. Move domain logic behind an API-owned service/repository boundary.
3. Stores and services own transaction boundaries and domain error translation. The route layer does not assemble public response dictionaries from internal rows.
4. Do not add new module-level global state. Use application state/dependency injection and explicit lifecycle ownership.
5. Long-running, streaming, or background work must have an explicit owner, cancellation/timeout behavior, and cross-process delivery plan if the API can run with more than one process.

## 6. Transports and delivery

- **JSON REST:** default for product CRUD, configuration, and command endpoints.
- **SSE:** server-to-client wakeup/progress only. Define event types, event IDs, reconnect/replay cursor, content headers, and whether catch-up is via REST. Never make receipt of an SSE frame the durable state mutation.
- **WebSocket:** define the frame protocol/version, authentication/origin checks, scope tuple, ordered delivery, reconnect/resume semantics, error frames, and backpressure limits.
- **Files/uploads/redirects:** define ownership, size/content validation, range/stream behavior, cache headers, and authorization on every fetch; redirects are not authorization.
- **Idempotency and retries:** stateful mutations that can be retried declare an idempotency key or an equivalent durable uniqueness/receipt contract. The mutation and its durable retry/receipt record must commit atomically, or use an equivalent durable workflow/outbox. Bind replay to the exact authenticated principal, tenant, target resource, route/method, and normalized request fingerprint; re-check current authorization and resource state before returning a stored replay so revoked access or changed/deleted state fails closed. Reclaimed attempts use fencing so stale writers fail closed.

## 7. Verification and gates

Every API slice must produce evidence for:

- request/response schema validation and OpenAPI/manifest parity;
- auth-negative matrix: unauthenticated, wrong tenant, wrong project, viewer/read-only, unknown role, and appropriate runtime/service cases;
- tenancy isolation for every organization/project/session identifier;
- domain service behavior, transaction/error mapping, and idempotency where applicable;
- streaming/WebSocket protocol behavior and reconnect if touched;
- route disposition and caller-migration/deletion proof;
- frontend/API schema compatibility for changed client contracts, including comparison against the last released contract/client and tests with supported older browsers, daemons, or integrations;
- classification of any breaking change, with explicit owner approval, migration plan, and deprecation/sunset window where compatibility is not preserved.

Required repository checks: `check:api-contracts`, `check:api-auth`, `check:api-boundaries`, `check:api-surface`, `check:api-clients`. They are wired in `package.json`, with merge-blocking equivalents in CI (`pr-checks.yml`); if a check is unavailable in a slice environment, record the exact gap and use existing endpoint contract tests plus the slice's focused tests as minimum evidence rather than silently skipping it.

## 8. Parallel work

Use the active checkout policy: work directly on the primary checkout unless the owner/PM explicitly approves another checkout or worktree. Parallel sessions own disjoint route families or service-domain slices with exact path allowlists and declared out-of-scope files; a worktree is optional and never required. Shared or generated files — `services/api/app/main.py`, route inventory, contract registry, OpenAPI/manifest, shared client types, dependency files — have a single integrator writer. Workers hand off changed files, contract delta, released-client compatibility, auth-negative results, tests, manifest/OpenAPI diff, remaining callers, and deletion proof. The integrator regenerates shared artifacts and runs the gates at merge.

## 9. Change control

Changes to this standard require an owner-approved technical/governance act. Update `governance/STACK.md`, this standard, the slice playbook, and the gates together when the rule changes. Do not create parallel root copies or a second hand-maintained contract.

## Worked examples

- Hard runtime/architecture example: `PDO-API-IMPROVEMENT-EXAMPLE-ROUTINE-MESSAGING.md` (routine peer messaging and stage completion) — the expected depth for durable delivery, receipts, attempts, fencing, and event semantics.
- Thin canonical endpoint examples: `PDO-API-BEFORE-AND-AFTER.md` (New Chat route migration) and `API-IMPROVEMENT-EXAMPLE.md` (project rename contract/service cleanup).
These files currently live at the repository root; move them into `docs/api/examples/` with links here when consolidating the examples.
