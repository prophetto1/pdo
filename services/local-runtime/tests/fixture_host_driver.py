"""Runs one real LocalRuntimeDaemon for the Phase 3 real API fixture."""

from __future__ import annotations

import asyncio
import json
import sys
import uuid
from pathlib import Path

from pdo_local_runtime.config import RuntimePaths
from pdo_local_runtime.credentials import KeyringBindingCredentialStore
from pdo_local_runtime.daemon import LocalRuntimeDaemon
from pdo_local_runtime.enrollment_rest import RestEnrollmentClient
from pdo_local_runtime.rest_state import RestRuntimeState


class _FileBackend:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.values = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}

    def _save(self):
        self.path.write_text(json.dumps(self.values), encoding="utf-8")

    def set_password(self, service, account, value):
        self.values[f"{service}\0{account}"] = value
        self._save()

    def get_password(self, service, account):
        return self.values.get(f"{service}\0{account}")

    def delete_password(self, service, account):
        self.values.pop(f"{service}\0{account}", None)
        self._save()


async def main() -> int:
    config = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    paths = RuntimePaths(Path(config["home"]))
    paths.home.mkdir(parents=True, exist_ok=True)
    state = RestRuntimeState(paths.database_path)
    credential_store = KeyringBindingCredentialStore(backend=_FileBackend(paths.home / "creds.json"))
    binding = state.get_rest_binding(config["binding_id"]) if config.get("binding_id") else None
    if binding is None and config.get("binding_id"):
        binding = state.get_rest_binding(config["binding_id"])
    if binding is None:
        active = state.list_active_rest_bindings()
        binding = active[0] if active else None
    if binding is None:
        binding = RestEnrollmentClient(
            state=state, credential_store=credential_store, runtime_version="0.1.0",
        ).pair(
            base_url=config["base_url"],
            enrollment_secret=config["enrollment_secret"],
            machine_label=f"fixture {config['role']}",
            allow_insecure_loopback=True,
            idempotency_key=config["pair_key"],
            installation_id=uuid.UUID(config["installation_id"]),
        )
    state.add_runtime_target(
        binding_public_id=binding.binding_public_id,
        agent_public_id=config["agent_public_id"],
        room_session_id=config["room_session_id"],
        harness_profile_id="codex",
        harness_kind="codex",
        harness_command=sys.executable,
        harness_args=[str(Path(__file__).with_name("fake_harness.py")), config["role"], config.get("beta_agent_public_id", ""), config.get("marker_file", "")],
    )
    daemon = LocalRuntimeDaemon(paths=paths, credential_store=credential_store)
    task = asyncio.create_task(daemon.run())
    await daemon.wait_until_started(timeout=15.0)
    Path(config["ready_file"]).write_text(json.dumps({"binding_id": binding.binding_public_id}), encoding="utf-8")
    return await task


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
