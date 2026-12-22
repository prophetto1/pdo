# PDO API Slice Playbook

Use the active owner/PM checkout policy: work in the primary checkout unless an exception is explicitly approved. A worktree is optional, never mandatory. Declare exact paths in scope and an explicit file allowlist; shared or generated files have one integrator writer.

## Slice header

```
slice_id:
act_id:
owner/session:
domain:
routes_in_scope:
disposition: canonical | internal | unmigrated -> replacement | legacy-delete
worktree/branch/checkout: primary | approved-exception
started_at:
```

## 1. Freeze current behavior

1. List every operation in scope (method, path, live handler file, line, contract entry).
2. List every caller: frontend API module/component, tests, scripts, runtime/MCP, internal service.
3. Record current request/response shapes, auth modes, tenancy parameters, error shapes, transport, and side effects.
4. Capture baseline tests and the exact command output.

## 2. Classify and authorize

1. Set one disposition per operation and the replacement route when unmigrated.
2. Name the auth/scope policy and the negative cases required.
3. List the exact paths this session may edit (`paths_in_scope`) and files explicitly out of scope.
4. Confirm shared files are owned by the integrator: `services/api/app/main.py`, route inventory, contract registry, generated OpenAPI/manifest, shared client types, package/dependency files.

## 3. Define the target contract

1. Request model: fields, constraints, `extra="forbid"`, defaults.
2. Response model: exact fields and status codes; no `Any`/free-form dict unless explicitly streaming.
3. Error contract: stable codes, statuses, and single envelope translation.
4. Auth/tenancy/CSRF/Origin/CORS matrix: allowed roles/scope plus denied cases.
5. Service boundary: route -> service -> repository/runtime; no direct store/Git/filesystem/PTY/runtime access in the handler.
6. Transport notes: JSON, SSE, WebSocket, file, upload, redirect, idempotency, replay/fencing, timeout/cancellation.
7. Retry/replay plan: mutation and durable receipt/idempotency record commit atomically (or durable workflow/outbox); exact principal/tenant/target/fingerprint binding; current authorization and state re-check before stored replay; concurrent-duplicate, expiry, mismatch, redaction.
8. Compatibility plan: last released contract/client reference, supported older client tests, break classification, deprecation owner/replacement/migration path, `Deprecation`/`Sunset` timing, and defined-period caller evidence or explicit owner-approved break before deletion.
9. Caller/migration plan: new route first, caller update, old route drain and deletion proof.

## 4. Implement in small reversible steps

1. Characterize existing behavior with tests.
2. Add or tighten models and error mapping.
3. Move domain logic behind a service/repository while preserving behavior.
4. Wire the canonical route/handler and update callers.
5. Regenerate OpenAPI/manifest/client types in the integrator-owned step.
6. Delete old route only with caller/telemetry evidence over a defined period or an explicit owner-approved breaking change, plus contract/inventory updates.

## 5. Verify

Record actual commands and outcomes:

- focused domain/contract tests;
- auth-negative matrix and tenant isolation;
- request validation and response schema validation;
- OpenAPI/manifest parity and frontend type/client check;
- released-contract compatibility tests with supported older clients, and deprecation/sunset evidence where applicable;
- streaming protocol tests if touched;
- route disposition and caller/telemetry/deletion proof;
- regression test lane applicable to the slice.

## 6. Handoff format

```
changed_files:
contract_delta:
released_client_compatibility:
auth_matrix:
tests_run:
openapi_manifest_delta:
caller_migration:
deletion_proof:
known_gaps:
```

Do not claim complete until the integrator has regenerated shared artifacts and the required checks have passed. If a required check does not exist yet, record the gap explicitly; do not silently skip it.

## Definition of done

- Correct disposition and replacement/deletion proof.
- Typed request, response, error, and event contracts in the owning plane's stack-native schema system.
- Centralized auth/tenancy with negative tests, including CSRF/Origin/CORS for cookie-authenticated mutations.
- Thin route; domain logic in an owned service/repository.
- Retry/replay atomicity, exact tenant/target binding, and replay re-authorization verified.
- Released-client compatibility verified or approved breaking change/deprecation recorded.
- Transport rules explicit and tested.
- Callers migrated or recorded with an owner; deletion evidence covers a defined period or approved break.
- Generated artifacts and route ledger current.
- No unexplained changes outside `paths_in_scope`.

Run `python scripts/check-python-requirements-sync.py` from the repository root to check API dependency declarations. CI runs the same check during API tests and before release.
