from __future__ import annotations

import ast
import asyncio
from datetime import UTC, datetime
from functools import lru_cache
import json
from pathlib import Path
import signal
import sys

import pytest

import app.runtime.subscription_process as subscription_process_module
from app.provider_catalog import ProviderCatalogService, select_catalog_adapter
from app.provider_connections import InMemoryProviderConnectionStore, ProviderConnection
from app.provider_execution import ProviderMessage, ProviderTurnRequest, provider_event_dict
from app.provider_resolution import (
    LlmResolutionRequest,
    ProviderConnectionResolver,
    ResolvedLlmExecutionPlan,
    ResolverContext,
    policy_revision,
)
from app.provider_target_policies import (
    CatalogTargetSnapshot,
    InMemoryProviderTargetPolicyStore,
    ProviderTargetPolicyService,
)
from app.provider_verification import (
    InMemoryProviderVerificationStore,
    ProviderVerificationService,
    ReadinessContext,
    TrustedVerificationResult,
)
from app.runtime.subscription_process import (
    SubscriptionRuntimeError,
    SubscriptionRuntimeScope,
    SubscriptionRuntimeSupervisor,
)
from app.schemas.provider_connections import CatalogTargetPolicyUpdate, LlmTarget
from app.service_roles import InMemoryServiceRoleAssignmentStore, ServiceRoleRegistry
from app.settings import Settings
from app.subscription_runtimes import SubscriptionRuntimeRegistry


ORG = "11111111-1111-1111-1111-111111111111"
PROJECT = "22222222-2222-2222-2222-222222222222"


def _write_stub(path: Path, *, provider: str, log_path: Path, slow: bool = False) -> None:
    version = "0.147.0" if provider == "codex" else "2.1.232"
    source = f"""from __future__ import annotations
import json
import os
from pathlib import Path
import sys

PROVIDER = {provider!r}
VERSION = {version!r}
LOG = Path({str(log_path)!r})
SLOW = {slow!r}

def emit(value):
    print(json.dumps(value, separators=(",", ":")), flush=True)

args = sys.argv[1:]
with LOG.open("a", encoding="utf-8") as handle:
    handle.write(json.dumps(args) + "\\n")
if "--version" in args:
    if os.environ.get("OPENAI_API_KEY") or os.environ.get("ANTHROPIC_API_KEY"):
        print("api_key=unexpected-inherited-secret")
        raise SystemExit(9)
    print(("codex-cli " if PROVIDER == "codex" else "") + VERSION)
    raise SystemExit(0)
if PROVIDER == "codex" and args and args[0] == "app-server":
    thread_id = "thread_stub"
    turn_id = "turn_stub"
    for raw in sys.stdin:
        request = json.loads(raw)
        method = request.get("method")
        with LOG.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps({{"request": method}}) + "\\n")
        if method == "initialize":
            emit({{"id": request["id"], "result": {{}}}})
        elif method == "initialized":
            pass
        elif method == "thread/start":
            emit({{"id": request["id"], "result": {{"thread": {{"id": thread_id}}}}}})
        elif method == "thread/resume":
            thread_id = request["params"]["threadId"]
            emit({{"id": request["id"], "result": {{"thread": {{"id": thread_id}}}}}})
        elif method == "turn/start":
            emit({{"id": request["id"], "result": {{"turn": {{"id": turn_id}}}}}})
            if not SLOW:
                emit({{"method": "item/started", "params": {{"item": {{"type": "agentMessage", "id": "msg_1"}}}}}})
                emit({{"method": "item/agentMessage/delta", "params": {{"delta": "hello "}}}})
                emit({{"method": "item/agentMessage/delta", "params": {{"delta": "world"}}}})
                emit({{"method": "thread/tokenUsage/updated", "params": {{"tokenUsage": {{"total": {{"inputTokens": 5, "outputTokens": 2}}}}}}}})
                emit({{"method": "item/completed", "params": {{"item": {{"type": "agentMessage", "id": "msg_1"}}}}}})
                emit({{"method": "turn/completed", "params": {{"turn": {{"id": turn_id, "status": "completed"}}}}}})
        elif method == "turn/interrupt":
            emit({{"id": request["id"], "result": {{}}}})
            emit({{"method": "turn/completed", "params": {{"turn": {{"id": turn_id, "status": "interrupted"}}}}}})
    raise SystemExit(0)
if PROVIDER == "claude" and args and args[0] == "auth":
    print("official auth action completed")
    raise SystemExit(0)
if PROVIDER == "claude":
    prompt = sys.stdin.read()
    emit({{"type": "system", "subtype": "init", "session_id": "33333333-3333-3333-3333-333333333333"}})
    emit({{"type": "stream_event", "event": {{"type": "content_block_delta", "delta": {{"type": "text_delta", "text": "hello "}}}}}})
    emit({{"type": "stream_event", "event": {{"type": "content_block_delta", "delta": {{"type": "text_delta", "text": "world"}}}}}})
    emit({{"type": "assistant", "message": {{"content": [{{"type": "text", "text": "hello world"}}]}}}})
    emit({{"type": "result", "is_error": False, "result": "hello world", "usage": {{"input_tokens": 5, "output_tokens": 2}}}})
    raise SystemExit(0)
raise SystemExit(0)
"""
    path.write_text(source, encoding="utf-8")


def _write_fault_stub(path: Path, *, mode: str) -> None:
    source = f"""from __future__ import annotations
import sys
import time

if "--version" in sys.argv[1:]:
    print("2.1.232")
    raise SystemExit(0)
_ = sys.stdin.read()
if {mode!r} == "malformed":
    print("{{not-json", flush=True)
elif {mode!r} == "crash":
    print("authorization=must-not-escape", file=sys.stderr, flush=True)
    raise SystemExit(7)
else:
    time.sleep(5)
"""
    path.write_text(source, encoding="utf-8")


def _registry() -> SubscriptionRuntimeRegistry:
    return SubscriptionRuntimeRegistry(
        Settings(
            PDO_PROVIDER_CODEX_SUBSCRIPTION_ENABLED=True,
            PDO_PROVIDER_CODEX_SUBSCRIPTION_EXECUTABLE=sys.executable,
            PDO_PROVIDER_CLAUDE_SUBSCRIPTION_ENABLED=True,
            PDO_PROVIDER_CLAUDE_SUBSCRIPTION_EXECUTABLE=sys.executable,
        )
    )


@lru_cache(maxsize=2)
def _plan(provider: str) -> ResolvedLlmExecutionPlan:
    if provider == "codex":
        provider_id = "openai"
        profile_id = "openai.codex-v1"
        model_id = "gpt-5.4"
        variant_id = "low"
        auth_method_id = "openai.codex-subscription"
        connection_public_id = f"pc_{'1' * 32}"
    else:
        provider_id = "anthropic"
        profile_id = "anthropic.claude-code-v1"
        model_id = "claude-sonnet-4-5"
        variant_id = "budget"
        auth_method_id = "anthropic.claude-code-subscription"
        connection_public_id = f"pc_{'2' * 32}"
    target = LlmTarget(
        capability="llm",
        provider_id=provider_id,
        model_id=model_id,
        variant_id=variant_id,
    )
    catalog = ProviderCatalogService.from_repository()
    descriptor = catalog.get_target(target)
    now = datetime.now(UTC)
    connections = InMemoryProviderConnectionStore()
    connection = connections.create(
        ProviderConnection(
            internal_id=None,
            public_id=connection_public_id,
            organization_id=ORG,
            label=f"{provider} subscription fake",
            provider_id=provider_id,
            connection_kind="subscription_runtime",
            auth_method_id=auth_method_id,
            capabilities=frozenset({"llm"}),
            endpoint_profile_id=None,
            runtime_profile_id=profile_id,
            enabled=True,
            status="connected",
            last_error_code=None,
            credential_expires_at=None,
            version=3,
            created_by_user_id=PROJECT,
            updated_by_user_id=PROJECT,
            created_at=now,
            updated_at=now,
            secret_present=False,
        )
    )
    adapter = select_catalog_adapter(
        descriptor,
        connection_kind=connection.connection_kind,
        auth_method_id=connection.auth_method_id,
        endpoint_profile_id=connection.endpoint_profile_id,
        runtime_profile_id=connection.runtime_profile_id,
    )
    policies = InMemoryProviderTargetPolicyStore()
    policy_service = ProviderTargetPolicyService(
        policies,
        lookup_target=lambda candidate: CatalogTargetSnapshot(
            target=candidate,
            composition_revision=catalog.composition_revision(),
            component_revision=catalog.get_target(candidate).component_revision,
        ),
    )
    policy = policy_service.set_enabled(
        organization_id=ORG,
        actor_user_id=PROJECT,
        request=CatalogTargetPolicyUpdate(target=target, enabled=True, expected_version=0),
    )
    verifications = ProviderVerificationService(InMemoryProviderVerificationStore())
    readiness_context = ReadinessContext(
        organization_id=ORG,
        connection_public_id=connection.public_id,
        connection_version=connection.version,
        capability="llm",
        target=target,
        cataloged=True,
        packaged=True,
        connected=True,
        target_enabled=True,
        catalog_composition_revision=catalog.composition_revision(),
        descriptor_revision=descriptor.component_revision,
        adapter_id=adapter.adapter_id,
        adapter_hash=adapter.runtime_artifact_sha256,
        runtime_revision=adapter.runtime_revision,
        policy_revision=policy_revision(policy),
    )
    verifications.record(
        TrustedVerificationResult.create(
            context=readiness_context,
            verification_kind="runtime",
            passed=True,
            prerequisites={
                "cataloged": True,
                "packaged": True,
                "connected": True,
                "target_enabled": True,
            },
            metrics={"stream_chunk_count": 2, "session_affinity_ok": True},
            safe_error_code=None,
            verifier_version="pdo.subscription-fake.v1",
            actor_user_id=PROJECT,
        )
    )
    resolver = ProviderConnectionResolver(
        catalog=catalog,
        connections=connections,
        policies=policies,
        verifications=verifications,
        service_roles=ServiceRoleRegistry(),
        role_assignments=InMemoryServiceRoleAssignmentStore(),
        subscription_runtimes=_registry(),
    )
    return resolver.resolve_llm(
        ResolverContext(
            organization_id=ORG,
            user_id=PROJECT,
            project_id=PROJECT,
            agent_public_id="agent-subscription-fake",
            session_public_id=f"session-{provider}",
            purpose="agent.launch",
            harness_id="provider-chat",
        ),
        LlmResolutionRequest(target=target, connection_public_id=connection.public_id),
    )


def _turn(index: int) -> ProviderTurnRequest:
    return ProviderTurnRequest(
        invocation_public_id=f"pi_{index:032x}",
        messages=(
            ProviderMessage("system", "Be concise."),
            ProviderMessage("user", f"private prompt {index}"),
        ),
        max_output_tokens=64,
    )


def test_twenty_turn_streaming_affinity_and_cleanup_for_each_eligible_profile(tmp_path) -> None:
    async def scenario() -> None:
        codex_log = tmp_path / "codex-argv.jsonl"
        claude_log = tmp_path / "claude-argv.jsonl"
        codex = tmp_path / "codex_stub.py"
        claude = tmp_path / "claude_stub.py"
        _write_stub(codex, provider="codex", log_path=codex_log)
        _write_stub(claude, provider="claude", log_path=claude_log)
        supervisor = SubscriptionRuntimeSupervisor(
            _registry(),
            test_entrypoints={
                "openai.codex-v1": codex,
                "anthropic.claude-code-v1": claude,
            },
        )
        scope = SubscriptionRuntimeScope(ORG, PROJECT, "agent-voice", "runtime-session-1")
        service = supervisor.bind(scope)
        for offset, provider in ((0, "codex"), (100, "claude")):
            for index in range(20):
                events = [
                    event async for event in service.stream(_plan(provider), _turn(offset + index))
                ]
                assert [event.type for event in events] == [
                    "ready",
                    "text_delta",
                    "text_delta",
                    "usage",
                    "finish",
                ]
                assert "".join(event.text for event in events if event.type == "text_delta") == (
                    "hello world"
                )
                assert events[-1].reason == "completed"
        assert await supervisor.active_invocation_ids() == ()
        await supervisor.shutdown()

        codex_records = [json.loads(line) for line in codex_log.read_text().splitlines()]
        codex_args = [record for record in codex_records if isinstance(record, list)]
        codex_requests = [record["request"] for record in codex_records if isinstance(record, dict)]
        assert sum(args[:1] == ["app-server"] for args in codex_args) == 20
        assert codex_requests.count("thread/start") == 1
        assert codex_requests.count("thread/resume") == 19
        claude_args = [json.loads(line) for line in claude_log.read_text().splitlines()]
        assert any("--session-id" in args for args in claude_args)
        assert sum("--resume" in args for args in claude_args) == 19
        assert all("private prompt" not in json.dumps(args) for args in codex_args + claude_args)

    asyncio.run(scenario())


def test_codex_cancellation_uses_turn_interrupt_and_reaps_process(tmp_path) -> None:
    async def scenario() -> None:
        log = tmp_path / "cancel-argv.jsonl"
        stub = tmp_path / "codex_slow.py"
        _write_stub(stub, provider="codex", log_path=log, slow=True)
        supervisor = SubscriptionRuntimeSupervisor(
            _registry(),
            test_entrypoints={"openai.codex-v1": stub},
            cancel_grace_seconds=1,
        )
        service = supervisor.bind(
            SubscriptionRuntimeScope(ORG, PROJECT, "agent-voice", "runtime-session-cancel")
        )
        stream = service.stream(_plan("codex"), _turn(500))
        first = await anext(stream)
        assert first.type == "ready"

        async def consume_remaining():
            return [event async for event in stream]

        consume_task = asyncio.create_task(consume_remaining())
        await service.cancel(first.invocation_public_id, "operator")
        remaining = await consume_task
        assert remaining[-1].type == "finish"
        assert remaining[-1].reason == "cancelled"
        assert await supervisor.active_invocation_ids() == ()

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("mode", "terminal_code"),
    [
        ("malformed", "provider.protocol.invalid_event"),
        ("crash", "provider.protocol.invalid_event"),
        ("timeout", "provider.protocol.invalid_order"),
    ],
)
def test_malformed_crashed_and_timed_out_subscription_children_fail_closed_and_reap(
    tmp_path,
    mode: str,
    terminal_code: str,
) -> None:
    async def scenario() -> None:
        stub = tmp_path / f"claude_{mode}.py"
        _write_fault_stub(stub, mode=mode)
        supervisor = SubscriptionRuntimeSupervisor(
            _registry(),
            test_entrypoints={"anthropic.claude-code-v1": stub},
            timeout_seconds=2,
            cancel_grace_seconds=0.2,
        )
        await supervisor.preflight("anthropic.claude-code-v1")
        if mode == "timeout":
            supervisor._timeout_seconds = 0.15
        service = supervisor.bind(
            SubscriptionRuntimeScope(ORG, PROJECT, "agent-fault", f"session-{mode}")
        )
        events = [event async for event in service.stream(_plan("claude"), _turn(700))]
        assert events[0].type == "ready"
        assert events[-1].type == "protocol_violation"
        assert events[-1].code == terminal_code
        assert "must-not-escape" not in json.dumps(
            [provider_event_dict(event) for event in events], default=str
        )
        assert await supervisor.active_invocation_ids() == ()
        await supervisor.shutdown()
        assert await supervisor.active_invocation_ids() == ()

    asyncio.run(scenario())


def test_runtime_home_and_ambient_credentials_are_not_read_or_copied(tmp_path, monkeypatch) -> None:
    source_path = Path(__file__).parents[1] / "app" / "runtime" / "subscription_process.py"
    source = source_path.read_text(encoding="utf-8")
    tree = ast.parse(source)
    calls = {
        node.func.attr
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
    }
    assert not {"read_text", "read_bytes"} & calls
    assert "CODEX_HOME" not in source
    assert '".codex"' not in source
    assert '".claude"' not in source

    fake_home = tmp_path / "official-runtime-home"
    fake_home.mkdir()
    (fake_home / "auth.json").write_text("must-not-be-read", encoding="utf-8")
    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setenv("USERPROFILE", str(fake_home))
    monkeypatch.setenv("OPENAI_API_KEY", "must-not-enter-child")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "must-not-enter-child")
    log = tmp_path / "preflight-log.jsonl"
    stub = tmp_path / "codex_preflight.py"
    _write_stub(stub, provider="codex", log_path=log)

    async def scenario() -> None:
        supervisor = SubscriptionRuntimeSupervisor(
            _registry(), test_entrypoints={"openai.codex-v1": stub}
        )
        preflight = await supervisor.preflight("openai.codex-v1")
        assert preflight.executable_version == "0.147.0"
        assert len(preflight.executable_sha256) == 64

    asyncio.run(scenario())
    assert (fake_home / "auth.json").read_text(encoding="utf-8") == "must-not-be-read"


def test_exact_version_mismatch_fails_closed(tmp_path) -> None:
    stub = tmp_path / "wrong_version.py"
    stub.write_text(
        "import sys\nprint('codex-cli 9.9.9')\n",
        encoding="utf-8",
    )

    async def scenario() -> None:
        supervisor = SubscriptionRuntimeSupervisor(
            _registry(), test_entrypoints={"openai.codex-v1": stub}
        )
        with pytest.raises(SubscriptionRuntimeError) as caught:
            await supervisor.preflight("openai.codex-v1")
        assert caught.value.code == "provider.subscription_runtime_version_mismatch"

    asyncio.run(scenario())


def test_preflight_cache_is_bound_to_effective_runtime_bytes(tmp_path) -> None:
    stub = tmp_path / "replaceable_runtime.py"
    stub.write_text("print('codex-cli 0.147.0')\n", encoding="utf-8")

    async def scenario() -> None:
        supervisor = SubscriptionRuntimeSupervisor(
            _registry(), test_entrypoints={"openai.codex-v1": stub}
        )
        initial = await supervisor.preflight("openai.codex-v1")
        stub.write_text("print('codex-cli 9.9.9')\n", encoding="utf-8")
        with pytest.raises(SubscriptionRuntimeError) as caught:
            await supervisor.preflight("openai.codex-v1")
        assert caught.value.code == "provider.subscription_runtime_version_mismatch"
        assert len(initial.executable_sha256) == 64

    asyncio.run(scenario())


def test_posix_subscription_termination_escalates_the_entire_process_group(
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

    monkeypatch.setattr(subscription_process_module.platform, "system", lambda: "Linux")
    monkeypatch.setattr(subscription_process_module.signal, "SIGKILL", sigkill, raising=False)
    monkeypatch.setattr(
        subscription_process_module.os,
        "getpgid",
        lambda _pid: 6789,
        raising=False,
    )
    monkeypatch.setattr(
        subscription_process_module.os,
        "killpg",
        lambda group_id, sent_signal: signals.append((group_id, sent_signal)),
        raising=False,
    )
    supervisor = object.__new__(SubscriptionRuntimeSupervisor)
    supervisor._cancel_grace_seconds = 0.01
    process = FakeProcess()

    asyncio.run(supervisor._terminate(process))

    assert signals == [(6789, signal.SIGTERM), (6789, sigkill)]
    assert process.parent_killed is False
