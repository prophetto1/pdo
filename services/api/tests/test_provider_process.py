from __future__ import annotations

import asyncio
import dataclasses
import shutil
import signal
from pathlib import Path
from types import SimpleNamespace

import pytest

import app.runtime.provider_process as provider_process_module
from app.runtime.provider_process import ProviderProcessRequest, ProviderProcessSupervisor
from tests.fixtures.fake_provider_server import FakeProviderServer


ROOT = Path(__file__).resolve().parents[3]
TEST_BUNDLE = ROOT / "packages" / "provider-runtime" / ".test-dist" / "pdo-provider-runtime.mjs"


def _node() -> Path:
    found = shutil.which("node")
    assert found is not None, "Node is required for provider lifecycle tests"
    return Path(found)


def _request(secret: str = "fixture-provider-secret") -> ProviderProcessRequest:
    return ProviderProcessRequest(
        invocation_public_id="pi_1234567890abcdef1234567890abcdef",
        adapter_id="opencode.http.openai-compatible",
        provider_id="pdo-test",
        model_id="pdo-test-model",
        endpoint_profile_id="pdo.test.openai-compatible",
        api_key=secret,
        messages=({"role": "user", "content": "Say hello."},),
        max_output_tokens=64,
    )


def _supervisor(server: FakeProviderServer, **kwargs) -> ProviderProcessSupervisor:
    assert TEST_BUNDLE.is_file(), "run the provider runtime test build first"
    return ProviderProcessSupervisor(
        node_executable=_node(),
        runtime_bundle=TEST_BUNDLE,
        extra_env={
            "PDO_PROVIDER_RUNTIME_TEST_MODE": "1",
            "PDO_PROVIDER_TEST_BASE_URL": server.base_url,
        },
        **kwargs,
    )


def test_fake_http_sse_streams_normalized_events_and_reaps_child() -> None:
    async def scenario() -> None:
        secret = "fixture-provider-secret-never-output"
        with FakeProviderServer() as server:
            supervisor = _supervisor(server)
            events = [event async for event in supervisor.stream(_request(secret))]
            assert [event.type for event in events] == [
                "ready",
                "text_delta",
                "text_delta",
                "usage",
                "finish",
            ]
            assert (
                "".join(event.text for event in events if event.type == "text_delta") == "Hello PDO"
            )
            assert server.requests[0]["path"] == "/v1/chat/completions"
            assert server.requests[0]["authorization"] == f"Bearer {secret}"
            assert all(secret not in repr(event) for event in events)
            assert await supervisor.active_invocation_ids() == ()

    asyncio.run(scenario())


def test_cancel_is_acknowledged_and_process_tree_is_reaped() -> None:
    async def scenario() -> None:
        with FakeProviderServer(mode="slow", delay_seconds=2.0) as server:
            supervisor = _supervisor(server, cancel_grace_seconds=1.0)
            stream = supervisor.stream(_request())
            ready = await anext(stream)
            assert ready.type == "ready"
            next_event = asyncio.create_task(anext(stream))
            await supervisor.cancel(_request().invocation_public_id, "operator")
            terminal = await asyncio.wait_for(next_event, timeout=3)
            assert terminal.type == "finish"
            assert terminal.reason == "cancelled"
            await stream.aclose()
            assert await supervisor.active_invocation_ids() == ()

    asyncio.run(scenario())


def test_tool_refusal_cancel_reason_is_accepted_by_the_api_runtime_contract() -> None:
    async def scenario() -> None:
        with FakeProviderServer() as server:
            supervisor = _supervisor(server)
            await supervisor.cancel(
                "pi_missing00000000000000000000000000",
                "unsupported_harness_capability",
            )

    asyncio.run(scenario())


def test_malformed_output_and_child_crash_fail_closed_without_orphans(tmp_path: Path) -> None:
    async def run_script(source: str):
        script = tmp_path / f"fixture-{len(tuple(tmp_path.iterdir()))}.mjs"
        script.write_text(source, encoding="utf-8")
        supervisor = ProviderProcessSupervisor(
            node_executable=_node(),
            runtime_bundle=script,
            timeout_seconds=2,
            cancel_grace_seconds=0.2,
        )
        events = [event async for event in supervisor.stream(_request())]
        assert await supervisor.active_invocation_ids() == ()
        return events

    malformed = asyncio.run(
        run_script('process.stdin.resume(); process.stdout.write("not-json\\n")')
    )
    assert malformed[-1].type == "protocol_violation"

    crashed = asyncio.run(run_script("process.exit(7)"))
    assert crashed[-1].type == "protocol_violation"


def test_timeout_terminates_unresponsive_child(tmp_path: Path) -> None:
    script = tmp_path / "hang.mjs"
    script.write_text("process.stdin.resume(); setInterval(() => {}, 1000)", encoding="utf-8")

    async def scenario() -> None:
        supervisor = ProviderProcessSupervisor(
            node_executable=_node(),
            runtime_bundle=script,
            timeout_seconds=0.1,
            cancel_grace_seconds=0.1,
        )
        events = [event async for event in supervisor.stream(_request())]
        assert events[-1].type == "protocol_violation"
        assert await supervisor.active_invocation_ids() == ()

    asyncio.run(scenario())


def test_model_id_accepts_router_slashes_and_rejects_traversal() -> None:
    def request(model_id: str) -> ProviderProcessRequest:
        return ProviderProcessRequest(
            invocation_public_id="pi_1234567890abcdef1234567890abcdef",
            adapter_id="opencode.http.openai-compatible",
            provider_id="pdo-test",
            model_id=model_id,
            endpoint_profile_id="pdo.test.openai-compatible",
            api_key="fixture-provider-secret",
            messages=({"role": "user", "content": "Say hello."},),
            max_output_tokens=16,
        )

    # Router-style "org/model" ids follow the provider-catalog contract.
    ProviderProcessSupervisor._validate_request(request("z-ai/glm-5.3-flash"))
    ProviderProcessSupervisor._validate_request(request("meta/llama-4-maverick/sub"))

    for model_id in ("meta/../secret", "/absolute/model", "back\\slash", ""):
        with pytest.raises(ValueError, match="model id is invalid"):
            ProviderProcessSupervisor._validate_request(request(model_id))

    # Non-model identity fields stay strict: slashes remain rejected there.
    with pytest.raises(ValueError, match="identity is invalid"):
        ProviderProcessSupervisor._validate_request(
            dataclasses.replace(request("pdo-test-model"), adapter_id="opencode.http/openai-compatible")
        )


def test_posix_termination_escalates_the_entire_process_group(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    signals: list[tuple[int, int | signal.Signals]] = []
    sigkill = getattr(signal, "SIGKILL", 9)

    class FakeProcess:
        pid = 4321
        returncode: int | None = None
        parent_killed = False

        async def wait(self) -> int:
            self.returncode = 0
            return 0

        def kill(self) -> None:
            self.parent_killed = True

    monkeypatch.setattr(provider_process_module.platform, "system", lambda: "Linux")
    monkeypatch.setattr(provider_process_module.signal, "SIGKILL", sigkill, raising=False)
    monkeypatch.setattr(provider_process_module.os, "getpgid", lambda _pid: 6789, raising=False)
    monkeypatch.setattr(
        provider_process_module.os,
        "killpg",
        lambda group_id, sent_signal: signals.append((group_id, sent_signal)),
        raising=False,
    )
    supervisor = object.__new__(ProviderProcessSupervisor)
    supervisor._cancel_grace_seconds = 0.01
    process = FakeProcess()

    asyncio.run(supervisor._terminate(SimpleNamespace(process=process)))

    assert signals == [(6789, signal.SIGTERM), (6789, sigkill)]
    assert process.parent_killed is False
