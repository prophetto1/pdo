from __future__ import annotations

import asyncio
import json
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

from pdo_local_runtime.api_client import RestRuntimeApi
from pdo_local_runtime.config import RestBindingConfig, RuntimePaths
from pdo_local_runtime.credentials import KeyringBindingCredentialStore
from pdo_local_runtime.harness import HarnessRunResult
from pdo_local_runtime.host_loop import RestHostLoop
from pdo_local_runtime.host_pipe import call_host_pipe
from pdo_local_runtime.rest_state import RestRuntimeState

ROOM = "22222222-2222-4222-8222-222222222222"
INSTALL = uuid.UUID("11111111-1111-4111-8111-111111111111")


class _Authority:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.calls = []
        self.inboxes = {"alpha": [], "beta": []}
        self.attempts = {}
        self.completions = []
        self.receipts = []
        self.actions = []
        self.message_seq = 0

    def handle(self, method, path, headers, body):
        with self.lock:
            parsed = json.loads(body) if body else None
            self.calls.append((method, path, headers, parsed))
            if path == "/api/runtime/v1/hosts/runtime-registrations":
                agent = "alpha" if headers.get("Authorization", "").endswith("A" * 43) else "beta"
                return 201, {"runtime_registration_id": f"reg-{agent}", "runtime_registration_public_id": f"rtreg_{agent}", "access_token": f"T{agent}" + "x" * 40, "refresh_token": f"R{agent}" + "r" * 40}
            if path.endswith("/stage-attempts/claim"):
                agent = "alpha" if "alpha" in path else "beta"
                key = headers["Idempotency-Key"]
                if key in self.attempts:
                    return 200, self.attempts[key]["envelope"]
                if agent == "beta" and not self.inboxes["beta"]:
                    return 204, None
                attempt_id = "att-alpha" if agent == "alpha" else "att-beta"
                if any(item["envelope"]["attempt_id"] == attempt_id for item in self.attempts.values()):
                    return 204, None
                envelope = {"attempt_id": attempt_id, "attempt_number": 1, "fence": 1, "status": "leased", "run_id": "run-fixture", "run_stage_id": f"stage-{agent}", "stage_key": "research", "agent_public_id": agent, "context": {}, "lease_expires_at": 9999999999.0}
                self.attempts[key] = {"owner_agent": agent, "envelope": envelope}
                return 200, envelope
            if path.endswith("/heartbeat"):
                return 200, {"status": "ok", "lease_expires_at": 9999999999.0}
            if path.endswith("/inbox/read"):
                agent = "alpha" if "att-alpha" in path else "beta"
                return 200, {"cursor": self.inboxes[agent][-1]["message_id"] if self.inboxes[agent] else None, "messages": list(self.inboxes[agent])}
            if path.endswith("/messages"):
                self.message_seq += 1
                msg = {"message_id": str(uuid.uuid4()), "inbox_sequence": self.message_seq, "content": parsed["content"]}
                self.inboxes[parsed["recipient_agent_public_id"]].append(msg)
                return 201, {"message_id": msg["message_id"], "status": "sent"}
            if path.endswith("/receipts"):
                self.receipts.append(parsed)
                return 200, {"receipt_id": f"r{len(self.receipts)}", "status": "confirmed"}
            if path.endswith("/actions"):
                self.actions.append(parsed)
                return 200, {"action_id": parsed["action_id"], "outcome": parsed["outcome"]}
            if path.endswith("/complete"):
                self.completions.append(parsed)
                return 200, {"status": "succeeded"}
            return 404, {"error": {"code": "not_found"}}


def make_authority_server():
    authority = _Authority()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            return

        def _serve(self, method):
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length) if length else None
            # Route by auth/body to fake agent in register; use token markers.
            status, response = authority.handle(method, urlparse(self.path).path, dict(self.headers), body)
            encoded = b"" if response is None else json.dumps(response).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            if encoded:
                self.wfile.write(encoded)

        def do_POST(self):
            self._serve("POST")

        def do_GET(self):
            self._serve("GET")

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return authority, server, f"http://127.0.0.1:{server.server_port}"


def _binding(agent: str) -> RestBindingConfig:
    return RestBindingConfig(
        binding_public_id=f"lrb_fixture_{agent}", host_id=f"host-{agent}", host_public_id=f"rth_fixture_{agent}",
        organization_public_id="org_fixture", project_public_id="proj_fixture", installation_id=INSTALL,
        runtime_base_url="http://127.0.0.1", allow_insecure_loopback=True,
        credential_account=f"binding:lrb_fixture_{agent}",
    )


def test_two_hosts_loopback_message_receipt_action_complete_and_beta_restart(tmp_path: Path) -> None:
    authority, server, base_url = make_authority_server()
    try:
        homes = {}
        states = {}
        stores = {}
        for agent in ("alpha", "beta"):
            paths = RuntimePaths(tmp_path / agent)
            paths.home.mkdir(parents=True, exist_ok=True)
            state = RestRuntimeState(paths.database_path)
            class _B:
                def __init__(self):
                    self.values = {}
                def set_password(self, s, a, v): self.values[(s, a)] = v
                def get_password(self, s, a): return self.values.get((s, a))
                def delete_password(self, s, a): self.values.pop((s, a), None)
            store = KeyringBindingCredentialStore(backend=_B())
            binding = RestBindingConfig(
                binding_public_id=f"lrb_fixture_{agent}", host_id=f"host-{agent}", host_public_id=f"rth_fixture_{agent}",
                organization_public_id="org_fixture", project_public_id="proj_fixture", installation_id=INSTALL,
                runtime_base_url=base_url, allow_insecure_loopback=True,
                credential_account=f"binding:lrb_fixture_{agent}",
            )
            state.add_rest_binding(binding)
            store.set(binding.binding_public_id, ("A" if agent == "alpha" else "B") * 43)
            state.add_runtime_target(
                binding_public_id=binding.binding_public_id, agent_public_id=agent, room_session_id=ROOM,
                harness_profile_id="codex", harness_kind="codex",
            )
            homes[agent] = paths
            states[agent] = state
            stores[agent] = (store, binding)

        sent = {}

        async def scenario():
            done = {"alpha": asyncio.Event(), "beta": asyncio.Event()}
            beta_first = {"flag": True}

            async def alpha_harness(descriptor, attempt, target):
                result = await asyncio.to_thread(call_host_pipe, descriptor, "routine_peer_send", {"recipient_agent_public_id": "beta", "content": "value-42"})
                sent.update(result)
                done["alpha"].set()
                return HarnessRunResult(session_id="sess-alpha", turn_id="turn-alpha", final_text="alpha sent value-42")

            async def beta_harness(descriptor, attempt, target):
                fetched = await asyncio.to_thread(call_host_pipe, descriptor, "routine_peer_read", {"limit": 5})
                if beta_first["flag"]:
                    beta_first["flag"] = False
                    raise RuntimeError("simulated host interruption after fetch")
                nonce = fetched["messages"][0]["proof"]["fetch_nonce"]
                done["beta"].set()
                return HarnessRunResult(
                    session_id="sess-beta", turn_id="turn-beta",
                    tool_events=[{"session_id": "sess-beta", "turn_id": "turn-beta", "tool_call_id": "tc-beta-write", "kind": "file_write", "status": "completed", "outcome": "succeeded", "text": f"wrote artifact value-42 {nonce}"}],
                    final_text="beta wrote value-42",
                )

            def make_loop(agent, harness):
                return RestHostLoop(
                    binding=stores[agent][1], target=states[agent].list_runtime_targets(stores[agent][1].binding_public_id)[0],
                    state=states[agent], credential_store=stores[agent][0], paths=homes[agent],
                    api=RestRuntimeApi(base_url=base_url), harness_runner=harness, poll_interval=0.01,
                )

            alpha_loop = make_loop("alpha", alpha_harness)
            beta_loop = make_loop("beta", beta_harness)
            alpha_task = asyncio.create_task(alpha_loop.run_until_stopped())
            beta_task = asyncio.create_task(beta_loop.run_until_stopped())
            await asyncio.wait_for(done["alpha"].wait(), timeout=5.0)
            # Beta fetched once then host task stopped (simulated crash/restart after fetch, before completion).
            for _ in range(100):
                if states["beta"].get_active_attempt("rtreg_beta") is not None:
                    break
                await asyncio.sleep(0.01)
            await beta_loop.stop()
            await asyncio.wait_for(beta_task, timeout=5.0)
            assert states["beta"].get_active_attempt("rtreg_beta") is not None
            # Restart beta host loop on persisted state; same claim key/envelope replays, fresh proof confirms.
            restarted = RestHostLoop(
                binding=stores["beta"][1], target=states["beta"].list_runtime_targets(stores["beta"][1].binding_public_id)[0],
                state=RestRuntimeState(homes["beta"].database_path), credential_store=stores["beta"][0], paths=homes["beta"],
                api=RestRuntimeApi(base_url=base_url), harness_runner=beta_harness, poll_interval=0.01,
            )
            restarted_task = asyncio.create_task(restarted.run_until_stopped())
            await asyncio.wait_for(done["beta"].wait(), timeout=5.0)
            for _ in range(100):
                if states["beta"].get_attempt("att-beta") and states["beta"].get_attempt("att-beta").status == "terminal":
                    break
                await asyncio.sleep(0.01)
            await alpha_loop.stop(); await restarted.stop()
            await asyncio.wait_for(alpha_task, timeout=5.0)
            await asyncio.wait_for(restarted_task, timeout=5.0)

        asyncio.run(scenario())
        assert sent["message_id"]
        assert len(authority.completions) == 2
        assert any(item["basis"] == "turn_evidence" and item.get("context", {}).get("native_basis") == "same_turn_nonce" for item in authority.receipts)
        assert any(item["provenance"] == "verified_host_product" for item in authority.actions)
        assert len([c for c in authority.calls if c[1].endswith('/stage-attempts/claim')]) >= 3
    finally:
        server.shutdown()
        server.server_close()
