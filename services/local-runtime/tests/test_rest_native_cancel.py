from __future__ import annotations

import asyncio
import json
import sys
import time
import uuid
from pathlib import Path

import pytest

from pdo_local_runtime.api_client import RestRuntimeApi
from pdo_local_runtime.config import RestBindingConfig, RuntimePaths
from pdo_local_runtime.credentials import KeyringBindingCredentialStore
from pdo_local_runtime.harness import HarnessUnavailableError
from pdo_local_runtime.harness_codex import CodexAcpAdapter
from pdo_local_runtime.host_loop import RestHostLoop
from pdo_local_runtime.rest_state import RestRuntimeState

INSTALL = uuid.UUID("11111111-1111-4111-8111-111111111111")
ROOM = "22222222-2222-4222-8222-222222222222"


class _Backend:
    def __init__(self):
        self.values = {}

    def set_password(self, service, account, value):
        self.values[(service, account)] = value

    def get_password(self, service, account):
        return self.values.get((service, account))

    def delete_password(self, service, account):
        self.values.pop((service, account), None)


def test_controlled_native_session_cancel_is_not_process_kill(tmp_path: Path) -> None:
    marker = tmp_path / "native_cancel.txt"
    script = tmp_path / "cancel_acp.py"
    script.write_text(
        "import json,sys,pathlib\n"
        "for line in sys.stdin:\n"
        "    if not line.strip(): continue\n"
        "    m=json.loads(line); method=m.get('method')\n"
        "    if method=='initialize': print(json.dumps({'jsonrpc':'2.0','id':m['id'],'result':{'protocolVersion':1}}),flush=True)\n"
        "    elif method=='session/new': print(json.dumps({'jsonrpc':'2.0','id':m['id'],'result':{'sessionId':'sess-cancel'}}),flush=True)\n"
        "    elif method=='session/prompt':\n"
        "        pid=m['id']\n"
        "        print(json.dumps({'jsonrpc':'2.0','method':'session/update','params':{'sessionId':'sess-cancel','update':{'sessionUpdate':'tool_call','toolCallId':'tc','title':'shell','kind':'execute','status':'in_progress'}}}),flush=True)\n"
        "        while True:\n"
        "            r=json.loads(sys.stdin.readline())\n"
        "            if r.get('method')=='session/cancel':\n"
        "                pathlib.Path(" + repr(str(marker)) + ").write_text('native-session-cancel',encoding='utf-8')\n"
        "                print(json.dumps({'jsonrpc':'2.0','id':pid,'result':{'stopReason':'cancelled'}}),flush=True)\n"
        "                break\n",
        encoding="utf-8",
    )
    descriptor = tmp_path / "session.json"
    descriptor.write_text("{}", encoding="utf-8")
    adapter = CodexAcpAdapter.for_command(sys.executable, [str(script)])

    async def scenario():
        task = asyncio.create_task(asyncio.to_thread(adapter.run_stage, descriptor_path=descriptor, prompt="x", cwd=tmp_path))
        for _ in range(100):
            if adapter._session_id == "sess-cancel":
                break
            await asyncio.sleep(0.01)
        assert adapter.cancel_session() is True
        with pytest.raises(HarnessUnavailableError):
            await asyncio.wait_for(task, timeout=3.0)

    asyncio.run(scenario())
    assert marker.read_text(encoding="utf-8") == "native-session-cancel"
    assert adapter._process is None and adapter._session_id is None


def test_immediate_next_launch_after_killed_child_reuses_adapter_cleanly(tmp_path: Path) -> None:
    launches = tmp_path / "launches.txt"
    post_marker = tmp_path / "post_cancel.txt"
    script = tmp_path / "two_launch_acp.py"
    script.write_text(
        "import json,sys,time,pathlib\n"
        "count_file=pathlib.Path(" + repr(str(launches)) + ")\n"
        "count=int(count_file.read_text()) if count_file.exists() else 0\n"
        "count+=1; count_file.write_text(str(count),encoding='utf-8')\n"
        "for line in sys.stdin:\n"
        "    if not line.strip(): continue\n"
        "    m=json.loads(line); method=m.get('method')\n"
        "    if method=='initialize': print(json.dumps({'jsonrpc':'2.0','id':m['id'],'result':{'protocolVersion':1}}),flush=True)\n"
        "    elif method=='session/new': print(json.dumps({'jsonrpc':'2.0','id':m['id'],'result':{'sessionId':'s'+str(count)}}),flush=True)\n"
        "    elif method=='session/prompt':\n"
        "        if count==1:\n"
        "            time.sleep(0.8)\n"
        "            pathlib.Path(" + repr(str(post_marker)) + ").write_text('late',encoding='utf-8')\n"
        "        print(json.dumps({'jsonrpc':'2.0','method':'session/update','params':{'sessionId':'s'+str(count),'update':{'sessionUpdate':'agent_message','content':[{'type':'text','text':'launch-'+str(count)}]}}}),flush=True)\n"
        "        print(json.dumps({'jsonrpc':'2.0','id':m['id'],'result':{'stopReason':'end_turn'}}),flush=True)\n",
        encoding="utf-8",
    )
    descriptor = tmp_path / "session.json"
    descriptor.write_text("{}", encoding="utf-8")
    adapter = CodexAcpAdapter.for_command(sys.executable, [str(script)])

    async def scenario():
        first = asyncio.create_task(asyncio.to_thread(adapter.run_stage, descriptor_path=descriptor, prompt="one", cwd=tmp_path))
        for _ in range(100):
            if adapter._session_id == "s1":
                break
            await asyncio.sleep(0.01)
        adapter.cancel()
        try:
            await asyncio.wait_for(first, timeout=3.0)
        except Exception:  # noqa: BLE001, S110 - killed child failure
            pass
        # Immediate next launch must succeed with clean channel/session ownership.
        second = await asyncio.to_thread(adapter.run_stage, descriptor_path=descriptor, prompt="two", cwd=tmp_path)
        assert second.final_text == "launch-2" and second.session_id == "s2"

    asyncio.run(scenario())
    time.sleep(0.9)
    assert not post_marker.exists()
    assert launches.read_text(encoding="utf-8") == "2"
    assert adapter._process is None and adapter._reader is None


def test_host_loop_stop_releases_active_attempt_with_cloud_reported_status(tmp_path: Path) -> None:
    paths = RuntimePaths(tmp_path / "home")
    paths.home.mkdir(parents=True, exist_ok=True)
    state = RestRuntimeState(paths.database_path)
    store = KeyringBindingCredentialStore(backend=_Backend())
    binding = RestBindingConfig(
        binding_public_id="lrb_release", host_id="h", host_public_id="rth_release",
        organization_public_id="org", project_public_id="proj", installation_id=INSTALL,
        runtime_base_url="https://pdo.example.test", allow_insecure_loopback=False,
        credential_account="binding:lrb_release",
    )
    state.add_rest_binding(binding)
    store.set(binding.binding_public_id, "H" * 43)
    target = {"agent_public_id": "alpha", "room_session_id": ROOM, "harness_profile_id": "codex", "harness_kind": "codex"}
    state.add_runtime_target(binding_public_id=binding.binding_public_id, **target)
    calls = []
    claims = {"n": 0}

    def transport(method, url, headers, body):
        if url.endswith("/hosts/runtime-registrations"):
            return 201, json.dumps({"runtime_registration_id": "reg-u", "runtime_registration_public_id": "rtreg_release", "access_token": "A" * 43, "refresh_token": "R" * 43}).encode()
        if url.endswith("/stage-attempts/claim"):
            if claims["n"] > 0:
                return 204, b""
            claims["n"] += 1
            return 200, json.dumps({"attempt_id": "att-release", "attempt_number": 1, "fence": 1, "status": "leased", "run_id": "run-r", "run_stage_id": "stage-r", "stage_key": "research", "agent_public_id": "alpha", "context": {}, "lease_expires_at": 9999999999.0}).encode()
        if url.endswith("/heartbeat"):
            return 200, json.dumps({"status": "ok", "lease_expires_at": 9999999999.0}).encode()
        if url.endswith("/release"):
            calls.append((url, json.loads(body)))
            return 200, json.dumps({"status": "released"}).encode()
        return 200, b"{}"

    started = {"future": None}
    async def waiting_harness(descriptor, attempt, target_arg):
        started["future"] = asyncio.get_running_loop().create_future()
        await started["future"]

    async def scenario():
        loop = RestHostLoop(
            binding=binding, target=target, state=state, credential_store=store, paths=paths,
            api=RestRuntimeApi(base_url=binding.runtime_base_url, transport=transport),
            harness_runner=waiting_harness, poll_interval=0.01,
        )
        task = asyncio.create_task(loop.run_until_stopped())
        for _ in range(150):
            if started["future"] is not None:
                break
            await asyncio.sleep(0.01)
        await loop.stop()
        await asyncio.wait_for(task, timeout=2.0)

    asyncio.run(scenario())
    assert calls and calls[0][1]["reason"] == "host_stopped"
    attempt = state.get_attempt("att-release")
    assert attempt.status == "terminal" and attempt.terminal_outcome == "released"
