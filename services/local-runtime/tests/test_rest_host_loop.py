from __future__ import annotations

import asyncio
import json
import uuid
from pathlib import Path
from typing import ClassVar

import pytest

from pdo_local_runtime.api_client import RestRuntimeApi, RuntimeApiError
from pdo_local_runtime.config import RestBindingConfig, RuntimePaths
from pdo_local_runtime.credentials import KeyringBindingCredentialStore
from pdo_local_runtime.harness import HarnessRunResult
from pdo_local_runtime.host_loop import RestHostLoop
from pdo_local_runtime.host_pipe import call_host_pipe
from pdo_local_runtime.rest_state import RestRuntimeState

INSTALL = uuid.UUID("11111111-1111-4111-8111-111111111111")
ROOM = "22222222-2222-4222-8222-222222222222"
HOST_CRED = "H" * 43


class _Backend:
    def __init__(self):
        self.values = {}

    def set_password(self, service, account, value):
        self.values[(service, account)] = value

    def get_password(self, service, account):
        return self.values.get((service, account))

    def delete_password(self, service, account):
        self.values.pop((service, account), None)


def test_host_loop_claims_fetches_via_pipe_confirms_receipt_reports_action_and_completes(tmp_path: Path) -> None:
    paths = RuntimePaths(tmp_path / "home")
    paths.home.mkdir(parents=True, exist_ok=True)
    state = RestRuntimeState(paths.database_path)
    backend_creds = _Backend()
    store = KeyringBindingCredentialStore(backend=backend_creds)
    binding = RestBindingConfig(
        binding_public_id="lrb_loop_test", host_id="host-1", host_public_id="rth_loop_test",
        organization_public_id="org_loop", project_public_id="proj_loop", installation_id=INSTALL,
        runtime_base_url="https://pdo.example.test", allow_insecure_loopback=False,
        credential_account="binding:lrb_loop_test",
    )
    state.add_rest_binding(binding)
    store.set(binding.binding_public_id, HOST_CRED)
    state.add_runtime_target(
        binding_public_id=binding.binding_public_id, agent_public_id="alpha", room_session_id=ROOM,
        harness_profile_id="codex", harness_kind="codex",
    )
    calls = []
    claim_count = {"n": 0}

    def transport(method, url, headers, body):
        parsed = json.loads(body) if body else None
        calls.append((method, url, headers, parsed))
        if url.endswith("/hosts/runtime-registrations"):
            return 201, json.dumps({
                "runtime_registration_id": "reg-uuid", "runtime_registration_public_id": "rtreg_loop_test",
                "access_token": "A" * 43, "refresh_token": "R" * 43,
            }).encode()
        if url.endswith("/stage-attempts/claim"):
            claim_count["n"] += 1
            if claim_count["n"] > 1:
                return 204, b""
            return 200, json.dumps({
                "attempt_id": "att-loop-1", "attempt_number": 1, "fence": 1, "status": "leased",
                "run_id": "run-loop", "run_stage_id": "stage-loop", "stage_key": "research",
                "agent_public_id": "alpha", "context": {"prompt": "PROMPT_SENTINEL"},
                "lease_expires_at": 9999999999.0,
            }).encode()
        if url.endswith("/heartbeat"):
            return 200, json.dumps({"status": "ok", "lease_expires_at": 9999999999.0}).encode()
        if url.endswith("/inbox/read"):
            return 200, json.dumps({
                "cursor": "33333333-3333-4333-8333-333333333333",
                "messages": [{"message_id": "44444444-4444-4444-8444-444444444444", "content": "value-42", "inbox_sequence": 1}],
            }).encode()
        if url.endswith("/receipts"):
            return 200, json.dumps({"receipt_id": "r1", "status": "confirmed"}).encode()
        if url.endswith("/actions"):
            return 200, json.dumps({"action_id": parsed["action_id"], "outcome": parsed["outcome"]}).encode()
        if url.endswith("/complete"):
            return 200, json.dumps({"status": "succeeded"}).encode()
        raise AssertionError(url)

    fetched = {}

    async def fake_harness(descriptor, attempt, target):
        result = await asyncio.to_thread(call_host_pipe, descriptor, "routine_peer_read", {"limit": 5})
        fetched.update(result)
        nonce = result["messages"][0]["proof"]["fetch_nonce"]
        return HarnessRunResult(
            session_id="sess-loop", turn_id="turn-loop",
            tool_events=[{
                "session_id": "sess-loop", "turn_id": "turn-loop", "tool_call_id": "tc-write",
                "kind": "file_write", "status": "completed", "outcome": "succeeded",
                "text": f"wrote artifact using value-42 nonce {nonce}",
            }],
            final_text="artifact written with value-42",
        )

    async def scenario():
        loop = RestHostLoop(
            binding=binding, target=state.list_runtime_targets(binding.binding_public_id)[0],
            state=state, credential_store=store, paths=paths,
            api=RestRuntimeApi(base_url=binding.runtime_base_url, transport=transport),
            harness_runner=fake_harness, poll_interval=0.01, adapter=None,
        )
        task = asyncio.create_task(loop.run_until_stopped())
        for _ in range(100):
            if any(url.endswith("/complete") for _, url, _, _ in calls):
                break
            await asyncio.sleep(0.01)
        await loop.stop()
        await asyncio.wait_for(task, timeout=2.0)

    asyncio.run(scenario())
    assert fetched["messages"][0]["content"] == "value-42"
    assert any(url.endswith("/receipts") for _, url, _, _ in calls)
    receipt_call = next(parsed for _, url, _, parsed in calls if url.endswith("/receipts"))
    assert receipt_call["basis"] == "turn_evidence"
    assert receipt_call["context"]["run_stage_id"] == "stage-loop"
    action_call = next(parsed for _, url, _, parsed in calls if url.endswith("/actions"))
    assert action_call["provenance"] == "verified_host_product"
    assert action_call["result_ref"] == "host-observed:sess-loop:turn-loop:tc-write"
    assert action_call["input_message_ids"] == ["44444444-4444-4444-8444-444444444444"]
    complete_call = next(parsed for _, url, _, parsed in calls if url.endswith("/complete"))
    assert complete_call["content"] == "artifact written with value-42"
    stored = state.get_attempt("att-loop-1")
    assert stored is not None and stored.status == "terminal" and stored.terminal_outcome == "succeeded"
    # cursor advanced to exact message UUID; prompt/nonce/body never entered SQLite.
    assert state.rest_cursor(runtime_registration_public_id="rtreg_loop_test", agent_public_id="alpha", run_id="run-loop") == ("44444444-4444-4444-8444-444444444444", 1)
    raw = paths.database_path.read_bytes()
    assert b"PROMPT_SENTINEL" not in raw and b"value-42" not in raw
    assert fetched["messages"][0]["proof"]["fetch_nonce"].encode() not in raw


def test_daemon_run_wires_rest_targets_alongside_v1_runtime(tmp_path: Path) -> None:
    from pdo_local_runtime.daemon import LocalRuntimeDaemon

    paths = RuntimePaths(tmp_path / "daemon-home")
    paths.home.mkdir(parents=True, exist_ok=True)
    state = RestRuntimeState(paths.database_path)
    state.add_rest_binding(RestBindingConfig(
        binding_public_id="lrb_daemon_test", host_id="host-d", host_public_id="rth_daemon_test",
        organization_public_id="org_d", project_public_id="proj_d", installation_id=INSTALL,
        runtime_base_url="https://pdo.example.test", allow_insecure_loopback=False,
        credential_account="binding:lrb_daemon_test",
    ))
    state.add_runtime_target(
        binding_public_id="lrb_daemon_test", agent_public_id="alpha", room_session_id=ROOM,
        harness_profile_id="codex", harness_kind="codex",
    )
    created = []

    class _Loop:
        def __init__(self, **kwargs):
            self.kwargs = kwargs
            self.stopped = asyncio.Event()
            self.terminal_error = None
            created.append(self)

        async def run_until_stopped(self):
            await self.stopped.wait()

        async def stop(self):
            self.stopped.set()

    async def scenario():
        daemon = LocalRuntimeDaemon(
            paths=paths, credential_store=_KeylessStore(),
            rest_loop_factory=lambda **kwargs: _Loop(**kwargs),
        )
        task = asyncio.create_task(daemon.run())
        await daemon.wait_until_started(timeout=5.0)
        assert len(created) == 1
        assert created[0].kwargs["binding"].binding_public_id == "lrb_daemon_test"
        assert created[0].kwargs["target"]["agent_public_id"] == "alpha"
        await daemon.stop()
        assert await asyncio.wait_for(task, timeout=5.0) == 0
        assert created[0].stopped.is_set()

    asyncio.run(scenario())


class _KeylessStore:
    def get(self, binding_public_id):
        return None

    def delete(self, binding_public_id):
        return None


def _loop_fixture_transport(callback):
    def transport(method, url, headers, body):
        if url.endswith("/hosts/runtime-registrations"):
            return 201, json.dumps({
                "runtime_registration_id": "reg-uuid", "runtime_registration_public_id": "rtreg_loop_dur",
                "access_token": "A" * 43, "refresh_token": "R" * 43,
            }).encode()
        if url.endswith("/stage-attempts/claim"):
            if callback.setdefault("claims", 0) > 0:
                return 204, b""
            callback["claims"] += 1
            return 200, json.dumps({
                "attempt_id": "att-loop-dur", "attempt_number": 1, "fence": 1, "status": "leased",
                "run_id": "run-dur", "run_stage_id": "stage-dur", "stage_key": "research",
                "agent_public_id": "alpha", "context": {}, "lease_expires_at": 9999999999.0,
            }).encode()
        if url.endswith("/heartbeat"):
            callback["heartbeats"] = callback.get("heartbeats", 0) + 1
            return 200, json.dumps({"status": "ok", "lease_expires_at": 9999999999.0}).encode()
        if url.endswith("/complete"):
            callback.setdefault("complete_keys", []).append(headers["Idempotency-Key"])
            if callback.get("lose_complete"):
                callback["lose_complete"] = False
                raise __import__("pdo_local_runtime.api_client", fromlist=["RuntimeApiError"]).RuntimeApiError(0, "network_error", "lost complete response", retryable=True)
            return 200, json.dumps({"status": "succeeded"}).encode()
        raise AssertionError(url)
    return transport


def _setup_loop_fixture(tmp_path: Path):
    paths = RuntimePaths(tmp_path / "home")
    paths.home.mkdir(parents=True, exist_ok=True)
    state = RestRuntimeState(paths.database_path)
    store = KeyringBindingCredentialStore(backend=_Backend())
    binding = RestBindingConfig(
        binding_public_id="lrb_loop_dur", host_id="host-d", host_public_id="rth_loop_dur",
        organization_public_id="org_d", project_public_id="proj_d", installation_id=INSTALL,
        runtime_base_url="https://pdo.example.test", allow_insecure_loopback=False,
        credential_account="binding:lrb_loop_dur",
    )
    state.add_rest_binding(binding)
    store.set(binding.binding_public_id, HOST_CRED)
    target = {"agent_public_id": "alpha", "room_session_id": ROOM, "harness_profile_id": "codex", "harness_kind": "codex"}
    state.add_runtime_target(binding_public_id=binding.binding_public_id, **target)
    return paths, state, store, binding, target


def test_host_loop_renews_lease_during_long_turn(tmp_path: Path) -> None:
    paths, state, store, binding, target = _setup_loop_fixture(tmp_path)
    counters: dict = {"claims": 0}

    async def slow_harness(descriptor, attempt, target_arg):
        await asyncio.sleep(0.25)
        return HarnessRunResult(session_id="sess-hb", turn_id="turn-hb", final_text="done")

    async def scenario():
        loop = RestHostLoop(
            binding=binding, target=target, state=state, credential_store=store, paths=paths,
            api=RestRuntimeApi(base_url=binding.runtime_base_url, transport=_loop_fixture_transport(counters)),
            harness_runner=slow_harness, poll_interval=0.01, heartbeat_interval=0.04,
        )
        task = asyncio.create_task(loop.run_until_stopped())
        for _ in range(150):
            if counters.get("complete_keys"):
                break
            await asyncio.sleep(0.01)
        await loop.stop()
        await asyncio.wait_for(task, timeout=2.0)

    asyncio.run(scenario())
    assert counters["heartbeats"] >= 3


def test_host_loop_recovers_lost_completion_with_same_key_after_restart(tmp_path: Path) -> None:
    paths, state, store, binding, target = _setup_loop_fixture(tmp_path)
    counters: dict = {"claims": 0, "lose_complete": True}

    async def harness(descriptor, attempt, target_arg):
        return HarnessRunResult(session_id="sess-dur", turn_id="turn-dur", final_text="durable result")

    first_errors = []

    async def scenario_first():
        loop = RestHostLoop(
            binding=binding, target=target, state=state, credential_store=store, paths=paths,
            api=RestRuntimeApi(base_url=binding.runtime_base_url, transport=_loop_fixture_transport(counters)),
            harness_runner=harness, poll_interval=0.01,
        )
        await asyncio.wait_for(loop.run_until_stopped(), timeout=3.0)
        first_errors.append(loop.terminal_error)

    asyncio.run(scenario_first())
    assert first_errors and first_errors[0] is not None
    assert len(counters["complete_keys"]) == 1
    assert state.get_attempt("att-loop-dur").status == "active"
    staged = paths.home / "staged-results" / "att-loop-dur.txt"
    assert staged.exists() and staged.read_text(encoding="utf-8") == "durable result"
    assert b"durable result" not in paths.database_path.read_bytes()

    # Restart: pending completion key + staged content replay before any claim/new harness output.
    async def scenario_restart():
        restarted = RestHostLoop(
            binding=binding, target=target, state=RestRuntimeState(paths.database_path),
            credential_store=store, paths=paths,
            api=RestRuntimeApi(base_url=binding.runtime_base_url, transport=_loop_fixture_transport(counters)),
            harness_runner=harness, poll_interval=0.01,
        )
        task = asyncio.create_task(restarted.run_until_stopped())
        for _ in range(150):
            if len(counters["complete_keys"]) >= 2:
                break
            await asyncio.sleep(0.01)
        await restarted.stop()
        await asyncio.wait_for(task, timeout=2.0)

    asyncio.run(scenario_restart())
    assert counters["complete_keys"][0] == counters["complete_keys"][1]
    assert len(counters["complete_keys"]) == 2
    assert state.get_attempt("att-loop-dur").status == "terminal"
    assert state.get_attempt("att-loop-dur").terminal_outcome == "succeeded"
    assert not staged.exists()


@pytest.mark.parametrize("lease_error", ["stale_attempt", "run_terminal"])
def test_host_loop_cancels_long_turn_on_stale_lease_without_completion(tmp_path: Path, lease_error: str) -> None:
    paths, state, store, binding, target = _setup_loop_fixture(tmp_path)
    counts = {"claims": 0, "stale": False, "complete": 0}
    cancelled = {"flag": False}

    def transport(method, url, headers, body):
        if url.endswith("/hosts/runtime-registrations"):
            return 201, json.dumps({"runtime_registration_id": "reg-uuid", "runtime_registration_public_id": "rtreg_loop_dur", "access_token": "A" * 43, "refresh_token": "R" * 43}).encode()
        if url.endswith("/stage-attempts/claim"):
            if counts["claims"] > 0:
                return 204, b""
            counts["claims"] += 1
            return 200, json.dumps({"attempt_id": "att-stale", "attempt_number": 1, "fence": 1, "status": "leased", "run_id": "run-s", "run_stage_id": "stage-s", "stage_key": "research", "agent_public_id": "alpha", "context": {}, "lease_expires_at": 9999999999.0}).encode()
        if url.endswith("/heartbeat"):
            if counts["stale"]:
                return 409, json.dumps({
                    "error": {"code": lease_error, "message": "Attempt is no longer active", "retryable": False}
                }).encode()
            return 200, json.dumps({"status": "ok", "lease_expires_at": 9999999999.0}).encode()
        if url.endswith("/complete"):
            counts["complete"] += 1
            return 200, json.dumps({"status": "succeeded"}).encode()
        if url.endswith(("/fail", "/release")):
            counts[url.rsplit("/", 1)[-1]] = counts.get(url.rsplit("/", 1)[-1], 0) + 1
            return 200, json.dumps({"status": "failed" if url.endswith("/fail") else "released"}).encode()
        return 200, b"{}"

    async def long_harness(descriptor, attempt, target_arg):
        future = asyncio.get_running_loop().create_future()
        cancelled["future"] = future
        await future

    async def scenario():
        loop = RestHostLoop(
            binding=binding, target=target, state=state, credential_store=store, paths=paths,
            api=RestRuntimeApi(base_url=binding.runtime_base_url, transport=transport),
            harness_runner=long_harness, poll_interval=0.01, heartbeat_interval=0.02,
        )
        task = asyncio.create_task(loop.run_until_stopped())
        for _ in range(100):
            if cancelled.get("future") is not None:
                break
            await asyncio.sleep(0.01)
        counts["stale"] = True
        for _ in range(100):
            if cancelled.get("future") is not None and cancelled["future"].cancelled():
                break
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.03)
        await loop.stop()
        await asyncio.wait_for(task, timeout=2.0)

    asyncio.run(scenario())
    assert cancelled.get("future") is not None and cancelled["future"].cancelled()
    assert counts["complete"] == 0
    assert state.get_attempt("att-stale").status == "terminal"
    assert state.get_attempt("att-stale").terminal_outcome is None


def test_host_loop_fails_harness_exception_and_releases_on_stop(tmp_path: Path) -> None:
    paths, state, store, binding, target = _setup_loop_fixture(tmp_path)
    terminal_calls = []

    def transport(method, url, headers, body):
        if url.endswith("/hosts/runtime-registrations"):
            return 201, json.dumps({"runtime_registration_id": "reg-uuid", "runtime_registration_public_id": "rtreg_loop_dur", "access_token": "A" * 43, "refresh_token": "R" * 43}).encode()
        if url.endswith("/stage-attempts/claim"):
            parsed = json.loads(body) if body else {}
            if terminal_calls and any(item[0] == "claim" for item in terminal_calls):
                return 204, b""
            # one claim only per attempt id marker based on idempotency key payload not enough; use stderr state file
            marker = paths.home / "claim_count"
            n = int(marker.read_text()) if marker.exists() else 0
            marker.write_text(str(n + 1))
            if n > 0:
                return 204, b""
            terminal_calls.append(("claim", parsed))
            return 200, json.dumps({"attempt_id": "att-fail", "attempt_number": 1, "fence": 1, "status": "leased", "run_id": "run-f", "run_stage_id": "stage-f", "stage_key": "research", "agent_public_id": "alpha", "context": {}, "lease_expires_at": 9999999999.0}).encode()
        if url.endswith("/heartbeat"):
            return 200, json.dumps({"status": "ok", "lease_expires_at": 9999999999.0}).encode()
        if url.endswith("/fail"):
            terminal_calls.append(("fail", headers["Idempotency-Key"], json.loads(body)))
            return 200, json.dumps({"status": "failed", "retry_scheduled": False}).encode()
        if url.endswith("/release"):
            terminal_calls.append(("release", headers["Idempotency-Key"], json.loads(body)))
            return 200, json.dumps({"status": "released"}).encode()
        return 200, b"{}"

    async def failing_harness(descriptor, attempt, target_arg):
        raise RuntimeError("harness blew up")

    async def scenario_fail():
        loop = RestHostLoop(
            binding=binding, target=target, state=state, credential_store=store, paths=paths,
            api=RestRuntimeApi(base_url=binding.runtime_base_url, transport=transport),
            harness_runner=failing_harness, poll_interval=0.01,
        )
        task = asyncio.create_task(loop.run_until_stopped())
        for _ in range(100):
            if any(item[0] == "fail" for item in terminal_calls):
                break
            await asyncio.sleep(0.01)
        await loop.stop()
        await asyncio.wait_for(task, timeout=2.0)

    asyncio.run(scenario_fail())
    fail_call = next(item for item in terminal_calls if item[0] == "fail")
    assert fail_call[2]["code"] == "harness_failed"
    assert state.get_attempt("att-fail").status == "terminal"
    assert state.get_attempt("att-fail").terminal_outcome == "failed"


def test_host_loop_receipt_nonce_in_final_native_turn_even_when_tool_completion_omits_body(tmp_path: Path) -> None:
    paths, state, store, binding, target = _setup_loop_fixture(tmp_path)
    calls = []
    def transport(method, url, headers, body):
        parsed = json.loads(body) if body else None
        calls.append((url, parsed))
        if url.endswith("/hosts/runtime-registrations"):
            return 201, json.dumps({"runtime_registration_id": "reg-uuid", "runtime_registration_public_id": "rtreg_loop_dur", "access_token": "A" * 43, "refresh_token": "R" * 43}).encode()
        if url.endswith("/stage-attempts/claim"):
            marker = paths.home / "claim_count"
            n = int(marker.read_text()) if marker.exists() else 0
            marker.write_text(str(n + 1))
            if n > 0:
                return 204, b""
            return 200, json.dumps({"attempt_id": "att-final", "attempt_number": 1, "fence": 1, "status": "leased", "run_id": "run-final", "run_stage_id": "stage-final", "stage_key": "research", "agent_public_id": "alpha", "context": {}, "lease_expires_at": 9999999999.0}).encode()
        if url.endswith("/heartbeat"):
            return 200, json.dumps({"status": "ok", "lease_expires_at": 9999999999.0}).encode()
        if url.endswith("/inbox/read"):
            return 200, json.dumps({"cursor": "33333333-3333-4333-8333-333333333333", "messages": [{"message_id": "44444444-4444-4444-8444-444444444444", "content": "value-99", "inbox_sequence": 1}]}).encode()
        if url.endswith("/receipts"):
            return 200, json.dumps({"receipt_id": "r1", "status": "confirmed"}).encode()
        if url.endswith("/complete"):
            return 200, json.dumps({"status": "succeeded"}).encode()
        return 200, b"{}"

    async def harness(descriptor, attempt, target_arg):
        fetched = await asyncio.to_thread(call_host_pipe, descriptor, "routine_peer_read", {})
        nonce = fetched["messages"][0]["proof"]["fetch_nonce"]
        # Real Codex tool completion can omit body/nonce; final native turn cites nonce.
        return HarnessRunResult(session_id="sess-real-mode", turn_id="turn-real", tool_events=[], final_text=f"final answer cites {nonce}")

    async def scenario():
        loop = RestHostLoop(
            binding=binding, target=target, state=state, credential_store=store, paths=paths,
            api=RestRuntimeApi(base_url=binding.runtime_base_url, transport=transport),
            harness_runner=harness, poll_interval=0.01,
        )
        task = asyncio.create_task(loop.run_until_stopped())
        for _ in range(150):
            if any(url.endswith("/complete") for url, _ in calls):
                break
            await asyncio.sleep(0.01)
        await loop.stop()
        await asyncio.wait_for(task, timeout=2.0)

    asyncio.run(scenario())
    receipt = next(parsed for url, parsed in calls if url.endswith("/receipts"))
    assert receipt["basis"] == "turn_evidence"
    assert receipt["context"]["native_session_id"] == "sess-real-mode"
    assert receipt["context"]["native_turn_id"] == "turn-real"
    assert receipt["context"]["native_basis"] == "same_turn_nonce"


def test_sse_resume_persists_cursor_and_refreshes_token_on_401(tmp_path: Path) -> None:
    paths, state, store, binding, target = _setup_loop_fixture(tmp_path)
    state.set_sse_cursor("rtreg_loop_dur", "5")
    source_calls = []
    mode = {"first": True, "round": 0}

    class _FakeSession:
        registration: ClassVar[dict[str, str]] = {"runtime_registration_public_id": "rtreg_loop_dur", "runtime_registration_id": "reg-uuid"}
        access_token = "OLD"
        api = None

        def refresh_access_token(self):
            self.access_token = "NEW"
            return "NEW"

    def source(registration_id, token, cursor):
        source_calls.append((registration_id, token, cursor))
        if mode["first"]:
            mode["first"] = False
            raise RuntimeApiError(401, "scope_denied", "expired")
        mode["round"] += 1
        if mode["round"] == 1:
            yield {"id": "6", "event": "peer.message", "data": {}}
            yield {"id": "7", "event": "attempt.updated", "data": {}}
            raise RuntimeApiError(0, "network_error", "reconnect")
        yield {"id": "8", "event": "peer.message", "data": {}}

    loop = RestHostLoop(
        binding=binding, target=target, state=state, credential_store=store, paths=paths,
        sse_enabled=True, sse_source=source, sse_reconnect_delay=0.01,
    )
    session = _FakeSession()

    async def scenario():
        task = asyncio.create_task(loop.sse_wakeup_loop(session))
        for _ in range(150):
            if any(call[2] == "7" for call in source_calls) and mode["round"] >= 2:
                break
            await asyncio.sleep(0.01)
        await loop.stop()
        await asyncio.wait_for(task, timeout=2.0)

    asyncio.run(scenario())
    assert source_calls[0] == ("reg-uuid", "OLD", "5")
    assert source_calls[1] == ("reg-uuid", "NEW", "5")
    # Reconnect after NetworkError used persisted Last-Event-ID 7.
    assert source_calls[-1] == ("reg-uuid", "NEW", "7")
    assert RestRuntimeState(paths.database_path).get_sse_cursor("rtreg_loop_dur") == "8"
