from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
import tomllib
from pathlib import Path

import grpc
import pytest
from grpc_health.v1 import health_pb2


REPO_ROOT = Path(__file__).resolve().parents[3]
API_ROOT = REPO_ROOT / "services" / "api"
GATEWAY_LAUNCHER = REPO_ROOT / "scripts" / "dev" / "run-local-runtime-gateway.ps1"
DAEMON_LAUNCHER = REPO_ROOT / "scripts" / "dev" / "run-local-runtime-daemon.ps1"
HEALTH_SCRIPT = API_ROOT / "scripts" / "check_local_runtime_gateway_health.py"
API_CMD = (
    'CMD ["sh", "-c", "alembic upgrade head && exec uvicorn app.asgi:app '
    '--host 0.0.0.0 --port ${PORT:-8840}"]'
)


def _load_health_module():
    assert HEALTH_SCRIPT.is_file()
    spec = importlib.util.spec_from_file_location("check_local_runtime_gateway_health", HEALTH_SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _fake_uv_environment(tmp_path: Path, *, exit_code: int) -> tuple[Path, dict[str, str]]:
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    invocation = tmp_path / "uv-invocation.txt"
    (fake_bin / "uv.cmd").write_text(
        "@echo off\r\n"
        "echo %*^|%PDO_LOCAL_RUNTIME_GATEWAY_HOST%:%PDO_LOCAL_RUNTIME_GATEWAY_PORT%>"
        f'"{invocation}"\r\n'
        f"exit /b {exit_code}\r\n",
        encoding="utf-8",
    )
    environment = os.environ.copy()
    environment.update(
        {
            "PATH": f"{fake_bin};{os.environ['PATH']}",
            "LOCALAPPDATA": str(tmp_path / "local-app-data"),
        }
    )
    environment.pop("PDO_LOCAL_RUNTIME_GATEWAY_HOST", None)
    environment.pop("PDO_LOCAL_RUNTIME_GATEWAY_PORT", None)
    return invocation, environment


def test_api_image_packages_gateway_protocol_without_changing_api_command() -> None:
    dockerfile = (API_ROOT / "Dockerfile").read_text(encoding="utf-8")

    assert "COPY services/api/pdo /app/services/api/pdo" in dockerfile
    assert "EXPOSE 8840 7110" in dockerfile
    assert dockerfile.count(API_CMD) == 1
    assert "alembic upgrade head && exec uvicorn" in API_CMD
    assert "app.local_runtime_gateway.server" not in API_CMD


def test_packaged_gateway_and_generated_health_protocol_import() -> None:
    from app.local_runtime_gateway.server import main
    from pdo.local_runtime.v1 import control_pb2

    assert callable(main)
    assert control_pb2.ClientFrame.DESCRIPTOR.full_name.endswith("ClientFrame")
    assert health_pb2.HealthCheckRequest.DESCRIPTOR.full_name == "grpc.health.v1.HealthCheckRequest"


def test_gateway_process_role_import_is_quiet_and_does_not_load_fastapi_runtime() -> None:
    command = (
        "import sys; "
        "from app.local_runtime_gateway.server import main; "
        "from pdo.local_runtime.v1 import control_pb2; "
        "assert callable(main); "
        "assert 'app.main' not in sys.modules; "
        "assert control_pb2.ClientFrame.DESCRIPTOR.full_name.endswith('ClientFrame'); "
        "print('gateway-import-ok')"
    )
    completed = subprocess.run(
        [sys.executable, "-c", command],
        cwd=API_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )

    assert completed.returncode == 0
    assert completed.stdout == "gateway-import-ok\n"
    assert completed.stderr == ""


def test_committed_gateway_defaults_are_safe_and_enrollment_disabled() -> None:
    with (API_ROOT / "config.toml").open("rb") as source:
        section = tomllib.load(source)["local_runtime"]

    assert section == {
        "gateway_host": "0.0.0.0",
        "gateway_port": 7110,
        "public_target": "",
        "reflection": False,
        "allow_insecure_loopback": False,
    }


def test_operator_launchers_use_external_uv_and_preserve_role_boundaries() -> None:
    gateway = GATEWAY_LAUNCHER.read_text(encoding="utf-8")
    daemon = DAEMON_LAUNCHER.read_text(encoding="utf-8")
    combined = f"{gateway}\n{daemon}".casefold()

    assert "api-uv-env.ps1" in gateway
    assert "PDO_DATABASE_URL" in gateway
    assert '"127.0.0.1"' in gateway
    assert "7110" in gateway
    assert "uv run --project services/api python -m app.local_runtime_gateway.server" in gateway
    assert "PDO_LOCAL_RUNTIME_PUBLIC_TARGET" not in gateway
    assert "sops" not in gateway.casefold()

    assert "local-runtime-uv-env.ps1" in daemon
    assert "uv run --project services/local-runtime pdo-local-runtime run" in daemon
    assert "credential" not in daemon.casefold()
    assert "env:" not in daemon.casefold()

    assert "services/api/.venv" not in combined
    assert "services/local-runtime/.venv" not in combined
    assert ".github/workflows" not in combined
    assert "fly.toml" not in combined


@pytest.mark.skipif(sys.platform != "win32", reason="PowerShell launcher contract is Windows-only")
def test_gateway_launcher_requires_database_and_propagates_child_exit(tmp_path: Path) -> None:
    invocation, environment = _fake_uv_environment(tmp_path, exit_code=23)
    environment["PDO_DATABASE_URL"] = "postgresql://redacted.invalid/pdo"

    completed = subprocess.run(
        [
            "powershell",
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(GATEWAY_LAUNCHER),
        ],
        cwd=REPO_ROOT,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )

    assert completed.returncode == 23
    assert invocation.read_text(encoding="utf-8").strip() == (
        "run --project services/api python -m app.local_runtime_gateway.server|127.0.0.1:7110"
    )
    assert environment["PDO_DATABASE_URL"] not in completed.stdout
    assert environment["PDO_DATABASE_URL"] not in completed.stderr


@pytest.mark.skipif(sys.platform != "win32", reason="PowerShell launcher contract is Windows-only")
def test_gateway_launcher_honors_explicit_private_bind(tmp_path: Path) -> None:
    invocation, environment = _fake_uv_environment(tmp_path, exit_code=0)
    environment["PDO_DATABASE_URL"] = "postgresql://redacted.invalid/pdo"

    completed = subprocess.run(
        [
            "powershell",
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(GATEWAY_LAUNCHER),
            "-BindHost",
            "10.20.30.40",
            "-Port",
            "7119",
        ],
        cwd=REPO_ROOT,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )

    assert completed.returncode == 0
    assert invocation.read_text(encoding="utf-8").strip().endswith("|10.20.30.40:7119")


@pytest.mark.skipif(sys.platform != "win32", reason="PowerShell launcher contract is Windows-only")
def test_gateway_launcher_rejects_public_bind_before_child_start(tmp_path: Path) -> None:
    invocation, environment = _fake_uv_environment(tmp_path, exit_code=0)
    environment["PDO_DATABASE_URL"] = "postgresql://redacted.invalid/pdo"

    completed = subprocess.run(
        [
            "powershell",
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(GATEWAY_LAUNCHER),
            "-BindHost",
            "8.8.8.8",
        ],
        cwd=REPO_ROOT,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )

    assert completed.returncode != 0
    assert not invocation.exists()
    assert environment["PDO_DATABASE_URL"] not in completed.stdout
    assert environment["PDO_DATABASE_URL"] not in completed.stderr


@pytest.mark.skipif(sys.platform != "win32", reason="PowerShell launcher contract is Windows-only")
def test_daemon_launcher_propagates_child_exit_without_database_or_secret_input(
    tmp_path: Path,
) -> None:
    invocation, environment = _fake_uv_environment(tmp_path, exit_code=29)
    environment.pop("PDO_DATABASE_URL", None)

    completed = subprocess.run(
        [
            "powershell",
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(DAEMON_LAUNCHER),
        ],
        cwd=REPO_ROOT,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )

    assert completed.returncode == 29
    assert invocation.read_text(encoding="utf-8").split("|", 1)[0] == (
        "run --project services/local-runtime pdo-local-runtime run"
    )


def test_health_probe_uses_three_second_deadline_and_safe_output(monkeypatch, capsys) -> None:
    module = _load_health_module()
    observed: dict[str, object] = {}

    class _Channel:
        def close(self) -> None:
            observed["closed"] = True

    class _Stub:
        def __init__(self, channel) -> None:
            observed["channel"] = channel

        def Check(self, request, *, timeout: float):
            observed["request"] = request
            observed["timeout"] = timeout
            return health_pb2.HealthCheckResponse(status=health_pb2.HealthCheckResponse.SERVING)

    channel = _Channel()
    def _insecure_channel(target, options):
        observed["target"] = target
        observed["options"] = options
        return channel

    monkeypatch.setattr(module.grpc, "insecure_channel", _insecure_channel)
    monkeypatch.setattr(module.health_pb2_grpc, "HealthStub", _Stub)

    assert module.main(["--target", "127.0.0.1:7110", "--insecure-loopback"]) == 0
    assert capsys.readouterr() == ("SERVING\n", "")
    assert observed["timeout"] == 3.0
    assert observed["target"] == "127.0.0.1:7110"
    assert observed["options"] == (("grpc.enable_http_proxy", 0),)
    assert observed["closed"] is True


def test_health_probe_reports_only_safe_grpc_status(monkeypatch, capsys) -> None:
    module = _load_health_module()

    class _Channel:
        def close(self) -> None:
            pass

    class _RpcError(grpc.RpcError):
        def code(self):
            return grpc.StatusCode.UNAVAILABLE

        def details(self):
            return "credential=fixture-secret path=C:/fixture/private"

    class _Stub:
        def __init__(self, _channel) -> None:
            pass

        def Check(self, _request, *, timeout: float):
            assert timeout == 3.0
            raise _RpcError()

    monkeypatch.setattr(module.grpc, "insecure_channel", lambda target, options: _Channel())
    monkeypatch.setattr(module.health_pb2_grpc, "HealthStub", _Stub)

    assert module.main(["--target", "127.0.0.1:7110", "--insecure-loopback"]) == 1
    assert capsys.readouterr() == ("UNAVAILABLE\n", "")


def test_health_probe_rejects_nonstandard_rpc_status_name(monkeypatch, capsys) -> None:
    module = _load_health_module()

    class _Channel:
        def close(self) -> None:
            pass

    class _UntrustedCode:
        name = "credential=fixture-secret path=C:/fixture/private"

    class _RpcError(grpc.RpcError):
        def code(self):
            return _UntrustedCode()

    class _Stub:
        def __init__(self, _channel) -> None:
            pass

        def Check(self, _request, *, timeout: float):
            assert timeout == 3.0
            raise _RpcError()

    monkeypatch.setattr(module.grpc, "insecure_channel", lambda target, options: _Channel())
    monkeypatch.setattr(module.health_pb2_grpc, "HealthStub", _Stub)

    assert module.main(["--target", "127.0.0.1:7110", "--insecure-loopback"]) == 1
    assert capsys.readouterr() == ("RPC_ERROR\n", "")


def test_health_probe_rejects_hostname_alias_for_plaintext(monkeypatch, capsys) -> None:
    module = _load_health_module()
    monkeypatch.setattr(
        module.grpc,
        "insecure_channel",
        lambda *_args, **_kwargs: pytest.fail("plaintext channel must not be created"),
    )

    assert module.main(["--target", "localhost:7110", "--insecure-loopback"]) == 2
    assert capsys.readouterr() == ("INVALID_ARGUMENT\n", "")


def test_public_runtime_docs_describe_private_gateway_release_status() -> None:
    readme = (REPO_ROOT / "services" / "local-runtime" / "README.md").read_text(
        encoding="utf-8"
    )
    normalized = readme.casefold()

    assert "7110" in readme
    assert "443" in readme
    assert "tls" in normalized
    assert "http/2" in normalized
    assert "package-ready" in normalized
    assert "pending deployment" in normalized
