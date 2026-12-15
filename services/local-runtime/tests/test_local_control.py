from __future__ import annotations

import importlib
import json
import re
from pathlib import Path
from uuid import UUID

import pytest

from pdo_local_runtime.config import BindingConfig, RuntimePaths
from pdo_local_runtime.state import RuntimeState

_BINDING_ID = "lrb_safe_control_test"


def _binding() -> BindingConfig:
    return BindingConfig(
        binding_public_id=_BINDING_ID,
        organization_public_id="org_safe_control_test",
        project_public_id="project_safe_control_test",
        installation_id=UUID("11111111-1111-4111-8111-111111111111"),
        grpc_target="127.0.0.1:7110",
        protocol_version=1,
        allow_insecure_loopback=True,
        credential_account=f"binding:{_BINDING_ID}",
    )


def _local_control_module():
    try:
        return importlib.import_module("pdo_local_runtime.local_control")
    except ModuleNotFoundError:
        pytest.fail("user-scoped local daemon control IPC is not implemented")


def test_local_control_protocol_is_user_scoped_bounded_and_non_extensible(
    tmp_path: Path,
) -> None:
    local_control = _local_control_module()
    paths_a = RuntimePaths(tmp_path / "operator-a")
    paths_b = RuntimePaths(tmp_path / "operator-b")
    endpoint_a = local_control.local_control_endpoint(paths_a)
    endpoint_b = local_control.local_control_endpoint(paths_b)
    address = str(getattr(endpoint_a, "address", endpoint_a))
    transport = str(getattr(endpoint_a, "transport", "local")).casefold()

    assert endpoint_a != endpoint_b
    assert "tcp" not in transport
    assert "://" not in address
    assert re.fullmatch(r"[^:]+:\d+", address) is None
    if isinstance(endpoint_a, Path):
        assert endpoint_a.is_relative_to(paths_a.home)
    assert local_control.MAX_CONTROL_MESSAGE_BYTES <= 512
    for action in ("binding-added", "prepare-binding-removal"):
        encoded = local_control.encode_control_request(
            action=action,
            binding_public_id="lrb_safe_control_test",
        )
        assert len(encoded) <= local_control.MAX_CONTROL_MESSAGE_BYTES
        assert encoded.startswith(b"{")
        assert json.loads(encoded.decode("utf-8")) == {
            "action": action,
            "binding_public_id": "lrb_safe_control_test",
        }
        decoded = local_control.decode_control_request(encoded)
        assert decoded.action == action
        assert decoded.binding_public_id == "lrb_safe_control_test"

    with pytest.raises(ValueError):
        local_control.decode_control_request(
            b'{"action":"exec","binding_public_id":"lrb_safe_control_test"}'
        )
    with pytest.raises(ValueError):
        local_control.decode_control_request(
            b'{"action":"binding-added","binding_public_id":"lrb_safe_control_test",'
            b'"secret":"forbidden"}'
        )
    with pytest.raises(ValueError):
        local_control.decode_control_request(
            b"{" + b"x" * (local_control.MAX_CONTROL_MESSAGE_BYTES + 1) + b"}"
        )


@pytest.mark.asyncio
async def test_cli_enroll_notifies_after_durable_local_commit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cli = importlib.import_module("pdo_local_runtime.cli")
    paths = RuntimePaths(tmp_path / "cli-enroll")
    timeline: list[str] = []

    class _Credentials:
        def __init__(self) -> None:
            self.values: dict[str, str] = {}

        def set(self, binding_public_id: str, credential: str) -> str:
            timeline.append("credential:set")
            self.values[binding_public_id] = credential
            return f"binding:{binding_public_id}"

        def get(self, binding_public_id: str) -> str | None:
            return self.values.get(binding_public_id)

        def delete(self, binding_public_id: str) -> None:
            self.values.pop(binding_public_id, None)

    class _State(RuntimeState):
        def add_binding(self, config: BindingConfig) -> None:
            timeline.append("state:add")
            super().add_binding(config)

    credentials = _Credentials()

    class _EnrollmentClient:
        def __init__(self, *, state, credential_store, runtime_version) -> None:
            assert runtime_version
            self.state = state
            self.credential_store = credential_store

        async def enroll(self, **_kwargs) -> BindingConfig:
            binding = _binding()
            self.credential_store.set(_BINDING_ID, "fixture-credential")
            self.state.add_binding(binding)
            return binding

    async def notify_binding_added(notify_paths, binding_public_id: str) -> None:
        inspection = RuntimeState(notify_paths.database_path)
        assert inspection.get_binding(binding_public_id) == _binding()
        inspection.close()
        assert credentials.get(binding_public_id) == "fixture-credential"
        timeline.append("control:add-ready")

    monkeypatch.setattr(cli, "RuntimeState", _State)
    monkeypatch.setattr(cli, "KeyringBindingCredentialStore", lambda: credentials)
    monkeypatch.setattr(cli, "EnrollmentClient", _EnrollmentClient)
    monkeypatch.setattr(cli, "read_enrollment_secret", lambda **_kwargs: "fixture-secret")
    monkeypatch.setattr(cli, "notify_binding_added", notify_binding_added, raising=False)
    args = cli.build_parser().parse_args(
        [
            "enroll",
            "--target",
            "127.0.0.1:7110",
            "--secret-stdin",
            "--allow-insecure-loopback",
        ]
    )

    assert await cli._dispatch(args, paths) == 0
    assert timeline == ["credential:set", "state:add", "control:add-ready"]


@pytest.mark.asyncio
async def test_cli_remove_waits_for_daemon_before_credential_and_state_deletion(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cli = importlib.import_module("pdo_local_runtime.cli")
    paths = RuntimePaths(tmp_path / "cli-remove")
    initial = RuntimeState(paths.database_path)
    initial.add_binding(_binding())
    initial.close()
    timeline: list[str] = []

    class _Credentials:
        def get(self, binding_public_id: str) -> str | None:
            return "fixture-credential" if binding_public_id == _BINDING_ID else None

        def delete(self, binding_public_id: str) -> None:
            assert binding_public_id == _BINDING_ID
            timeline.append("credential:delete")

    class _State(RuntimeState):
        def remove_binding(self, binding_public_id: str) -> bool:
            timeline.append("state:remove")
            return super().remove_binding(binding_public_id)

    async def prepare_binding_removal(
        prepare_paths,
        binding_public_id: str,
    ) -> bool:
        inspection = RuntimeState(prepare_paths.database_path)
        assert inspection.get_binding(binding_public_id) == _binding()
        inspection.close()
        timeline.append("control:remove-ready")
        return True

    monkeypatch.setattr(cli, "RuntimeState", _State)
    monkeypatch.setattr(cli, "KeyringBindingCredentialStore", _Credentials)
    monkeypatch.setattr(
        cli,
        "prepare_binding_removal",
        prepare_binding_removal,
        raising=False,
    )
    args = cli.build_parser().parse_args(["remove-binding", _BINDING_ID, "--yes"])

    assert await cli._dispatch(args, paths) == 0
    assert timeline == ["control:remove-ready", "credential:delete", "state:remove"]
