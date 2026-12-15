from __future__ import annotations

import importlib
import inspect
import io
from pathlib import Path

import grpc
import pytest
from fake_gateway import (
    BINDING_A,
    CREDENTIAL_A,
    FOUNDATION_CAPABILITIES,
    INSTALLATION_ID,
    ORGANIZATION_ID,
    PROJECT_A,
    FakeGateway,
)

from pdo.local_runtime.v1 import common_pb2
from pdo_local_runtime.cli import build_parser
from pdo_local_runtime.state import RuntimeState


class _RecordingCredentialStore:
    def __init__(self, timeline: list[str]) -> None:
        self.timeline = timeline
        self.values: dict[str, str] = {}

    def set(self, binding_public_id: str, credential: str) -> str:
        self.timeline.append(f"credential:{binding_public_id}")
        self.values[binding_public_id] = credential
        return f"binding:{binding_public_id}"

    def get(self, binding_public_id: str) -> str | None:
        return self.values.get(binding_public_id)

    def delete(self, binding_public_id: str) -> None:
        self.values.pop(binding_public_id, None)


class _RecordingState(RuntimeState):
    def __init__(self, database_path: Path, timeline: list[str]) -> None:
        self.timeline = timeline
        super().__init__(database_path)

    def add_binding(self, config) -> None:
        self.timeline.append(f"binding:{config.binding_public_id}")
        super().add_binding(config)


def _enrollment_module():
    return importlib.import_module("pdo_local_runtime.enrollment")


def test_cli_accepts_only_interactive_or_explicit_stdin_secret_input() -> None:
    parser = build_parser()
    parsed = parser.parse_args(
        [
            "enroll",
            "--target",
            "127.0.0.1:7110",
            "--secret-stdin",
            "--allow-insecure-loopback",
        ]
    )

    assert parsed.secret_stdin is True
    assert not hasattr(parsed, "enrollment_secret")
    with pytest.raises(SystemExit):
        parser.parse_args(
            [
                "enroll",
                "--target",
                "127.0.0.1:7110",
                "--enrollment-secret",
                "forbidden-command-line-secret",
            ]
        )
    assert "--enrollment-secret" not in parser.format_help()


def test_secret_reader_uses_getpass_or_explicit_stdin_and_ignores_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    enrollment = _enrollment_module()
    monkeypatch.setenv("PDO_LOCAL_RUNTIME_ENROLLMENT_SECRET", "forbidden-environment-secret")
    calls: list[str] = []

    interactive = enrollment.read_enrollment_secret(
        secret_stdin=False,
        stdin=io.StringIO("forbidden-stdin-secret\n"),
        getpass_reader=lambda prompt: calls.append(prompt) or "interactive-secret",
    )
    piped = enrollment.read_enrollment_secret(
        secret_stdin=True,
        stdin=io.StringIO("stdin-secret\nignored-second-line\n"),
        getpass_reader=lambda _prompt: pytest.fail("getpass used for --secret-stdin"),
    )

    assert interactive == "interactive-secret"
    assert piped == "stdin-secret"
    assert len(calls) == 1
    source = inspect.getsource(enrollment)
    assert "PDO_LOCAL_RUNTIME_ENROLLMENT_SECRET" not in source


@pytest.mark.asyncio
async def test_enrollment_defaults_to_secure_channel_and_exact_fifteen_second_deadline(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    enrollment = _enrollment_module()
    timeline: list[str] = []
    state = _RecordingState(tmp_path / "state.sqlite3", timeline)
    state.get_or_create_installation_id = lambda: INSTALLATION_ID
    credentials = _RecordingCredentialStore(timeline)

    async with FakeGateway() as gateway:
        observed: dict[str, object] = {}

        class DeadlineRecorder(grpc.aio.UnaryUnaryClientInterceptor):
            async def intercept_unary_unary(self, continuation, call_details, request):
                observed["timeout"] = call_details.timeout
                return await continuation(call_details, request)

        real_channel = grpc.aio.insecure_channel(
            gateway.target, interceptors=[DeadlineRecorder()]
        )
        tls_credentials = object()
        monkeypatch.setattr(enrollment.grpc, "ssl_channel_credentials", lambda: tls_credentials)

        def secure_channel(target, channel_credentials, *, options):
            observed.update(
                target=target,
                credentials=channel_credentials,
                options=tuple(options),
            )
            return real_channel

        monkeypatch.setattr(enrollment.grpc.aio, "secure_channel", secure_channel)
        monkeypatch.setattr(
            enrollment.grpc.aio,
            "insecure_channel",
            lambda *_args, **_kwargs: pytest.fail("default enrollment downgraded to insecure"),
        )
        client = enrollment.EnrollmentClient(
            state=state,
            credential_store=credentials,
            runtime_version="0.1.0",
        )
        enrolled = await client.enroll(
            target=gateway.target,
            enrollment_secret="one-time-enrollment-secret",
            machine_label="PDO Workstation",
            allow_insecure_loopback=False,
        )

    assert observed == {
        "target": gateway.target,
        "credentials": tls_credentials,
        "options": enrollment.CHANNEL_OPTIONS,
        "timeout": 15.0,
    }
    assert gateway.enrollment_deadlines
    assert gateway.enrollment_deadlines[0] is not None
    assert gateway.enrollment_deadlines[0] > 0
    assert enrolled.binding_public_id == BINDING_A
    assert not hasattr(enrolled, "binding_credential")


@pytest.mark.asyncio
async def test_insecure_transport_requires_loopback_and_explicit_local_test_mode(
    tmp_path: Path,
) -> None:
    enrollment = _enrollment_module()
    state = RuntimeState(tmp_path / "state.sqlite3")
    credentials = _RecordingCredentialStore([])
    client = enrollment.EnrollmentClient(
        state=state,
        credential_store=credentials,
        runtime_version="0.1.0",
    )

    with pytest.raises(ValueError, match="loopback"):
        await client.enroll(
            target="gateway.example.test:443",
            enrollment_secret="one-time-enrollment-secret",
            machine_label="PDO Workstation",
            allow_insecure_loopback=True,
        )

    async with FakeGateway() as gateway:
        enrolled = await client.enroll(
            target=gateway.target,
            enrollment_secret="one-time-enrollment-secret",
            machine_label="PDO Workstation",
            allow_insecure_loopback=True,
        )
    assert enrolled.allow_insecure_loopback is True


def test_insecure_numeric_loopback_channel_disables_http_proxy_mapping(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    enrollment = _enrollment_module()
    observed: dict[str, object] = {}
    channel = object()

    def insecure_channel(target, *, options):
        observed.update(target=target, options=tuple(options))
        return channel

    monkeypatch.setattr(enrollment.grpc.aio, "insecure_channel", insecure_channel)
    monkeypatch.setattr(
        enrollment.grpc.aio,
        "secure_channel",
        lambda *_args, **_kwargs: pytest.fail("explicit loopback used secure channel"),
    )

    created = enrollment.create_channel(
        target="127.0.0.1:7110",
        allow_insecure_loopback=True,
    )

    assert created is channel
    assert observed["target"] == "127.0.0.1:7110"
    assert ("grpc.enable_http_proxy", 0) in observed["options"]


@pytest.mark.asyncio
async def test_enrollment_persists_credential_before_only_the_safe_binding_row(
    tmp_path: Path,
) -> None:
    enrollment = _enrollment_module()
    timeline: list[str] = []
    database_path = tmp_path / "state.sqlite3"
    state = _RecordingState(database_path, timeline)
    state.get_or_create_installation_id = lambda: INSTALLATION_ID
    credentials = _RecordingCredentialStore(timeline)
    client = enrollment.EnrollmentClient(
        state=state,
        credential_store=credentials,
        runtime_version="0.1.0",
    )

    async with FakeGateway() as gateway:
        safe_binding = await client.enroll(
            target=gateway.target,
            enrollment_secret="one-time-enrollment-secret",
            machine_label="PDO Workstation",
            allow_insecure_loopback=True,
        )

    request = gateway.enrollment_requests[0]
    assert request.enrollment_secret == "one-time-enrollment-secret"
    assert request.runtime.installation_id == str(INSTALLATION_ID)
    assert request.runtime.machine_label == "PDO Workstation"
    assert request.runtime.platform == common_pb2.RUNTIME_PLATFORM_WINDOWS
    assert request.runtime.runtime_version == "0.1.0"
    assert request.protocol_version == 1
    assert tuple(request.runtime.capabilities) == FOUNDATION_CAPABILITIES
    assert timeline == [f"credential:{BINDING_A}", f"binding:{BINDING_A}"]
    assert credentials.get(BINDING_A) == CREDENTIAL_A
    assert safe_binding.organization_public_id == ORGANIZATION_ID
    assert safe_binding.project_public_id == PROJECT_A
    assert safe_binding.credential_account == f"binding:{BINDING_A}"
    assert CREDENTIAL_A.encode() not in database_path.read_bytes()
