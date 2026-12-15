"""Real Phase 2 REST/Postgres + two real LocalRuntimeDaemon processes + beta restart fixture.

Run with services/api venv and disposable Postgres lane:
  PDO_TEST_DATABASE_LANE=ci-container PDO_TEST_DATABASE_URL=... python tests/fixtures/phase3_real_daemons.py
"""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "api"))

import traceback

import uvicorn
from app.local_runtime_bindings import LocalRuntimeBindingService
from app.routes.routines import router as routines_router
from app.routes.runtime_protocol import router as runtime_protocol_router
from app.stores.local_runtime_bindings_db import SqlAlchemyLocalRuntimeBindingStore
from app.stores.routines_db import SqlAlchemyRoutineStore
from app.stores.runtime_protocol_db import SqlAlchemyRuntimeProtocolStore
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from sqlalchemy import text
from starlette.requests import Request
from tests.postgres_support import reset_shared_test_database
from tests.test_runtime_protocol_postgres import _seed_scope


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def main() -> int:
    repo = Path(__file__).resolve().parents[4]
    engine = reset_shared_test_database()
    seed = _seed_scope(engine)
    # Valid parallel topology: both agents' stages live in the same phase; Beta
    # requires Alpha's fresh marker. Avoids later-phase completion cancelling an
    # earlier phase stage (not the normal scheduler path).
    with engine.begin() as conn:
        conn.execute(text("UPDATE project_routine_run_stages SET phase_key='research', phase_order=0, stage_order=1, status='ready', waiting_reason='' WHERE id=:id"), {"id": uuid.UUID(seed["stage_draft_id"])})
    store = SqlAlchemyRuntimeProtocolStore(engine)
    app = FastAPI()
    app.include_router(runtime_protocol_router)
    app.include_router(routines_router)
    app.state.runtime_protocol_store = store
    app.state.routine_store = SqlAlchemyRoutineStore(engine)

    @app.exception_handler(Exception)
    async def _trace(request: Request, exc: Exception):
        traceback.print_exc()
        return JSONResponse(status_code=500, content={"error": {"code": "fixture_trace", "message": str(exc)}})
    port = free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    assert server.started, "API server did not start"
    base_url = f"http://127.0.0.1:{port}"
    grant_service = LocalRuntimeBindingService(SqlAlchemyLocalRuntimeBindingStore(engine))
    companion_python = os.environ.get("COMPANION_PYTHON") or str(Path(os.environ["LOCALAPPDATA"]) / "uv/envs/pdo-local-runtime/Scripts/python.exe")
    driver = str(repo / "services/local-runtime/tests/fixture_host_driver.py")
    work = Path(tempfile.mkdtemp(prefix="pdo-phase3-real-"))
    processes = []
    logs = []
    configs = {}
    try:
        for role, agent_id, key in (("alpha", seed["alpha_public_id"], "fixture-pair-alpha"), ("beta", seed["beta_public_id"], "fixture-pair-beta")):
            grant = grant_service.create_enrollment(
                organization_id=seed["organization_id"], project_id=seed["project_id"], actor_user_id=seed["user_id"],
            )
            home = work / role
            home.mkdir(parents=True, exist_ok=True)
            config = {
                "role": role,
                "home": str(home),
                "base_url": base_url,
                "enrollment_secret": grant.enrollment_secret,
                "pair_key": key,
                "installation_id": str(uuid.uuid4()),
                "binding_id": "",
                "agent_public_id": agent_id,
                "beta_agent_public_id": seed["beta_public_id"],
                "room_session_id": seed["chat_session_id"],
                "ready_file": str(home / "ready.json"),
                "marker_file": str(home / "beta_fetched.marker") if role == "beta" else "",
            }
            config_path = home / "driver.json"
            config_path.write_text(json.dumps(config), encoding="utf-8")
            log_path = home / "daemon.log"
            log = log_path.open("w", encoding="utf-8")
            env = os.environ.copy()
            env["PYTHONPATH"] = str(repo / "services/local-runtime/src")
            env["PDO_LOCAL_RUNTIME_HOME"] = str(home)
            proc = subprocess.Popen([companion_python, driver, str(config_path)], cwd=str(repo / "services/local-runtime"), stdout=log, stderr=subprocess.STDOUT, env=env)
            processes.append((role, proc, config_path, log, log_path))
            logs.append(log)
            configs[role] = config_path
        for role, proc, config_path, log, log_path in processes:
            ready = Path(json.loads(config_path.read_text(encoding="utf-8"))["ready_file"])
            for _ in range(200):
                if ready.exists():
                    break
                if proc.poll() is not None:
                    raise RuntimeError(f"{role} daemon exited early: {log_path.read_text(encoding='utf-8')}")
                time.sleep(0.05)
            if not ready.exists():
                raise RuntimeError(f"{role} daemon not ready")

        # Wait for both real runtime registrations through the API/Postgres.
        for _ in range(200):
            with engine.connect() as conn:
                count = conn.execute(text("SELECT count(*) FROM runtime_registrations WHERE status='active'")).scalar_one()
                host_count = conn.execute(text("SELECT count(*) FROM runtime_hosts")).scalar_one()
            if count >= 2 and host_count >= 2:
                break
            time.sleep(0.05)
        else:
            raise RuntimeError("runtime registrations not created")

        alpha_attempt = store.publish_stage_attempt(
            organization_id=seed["organization_id"], project_id=seed["project_id"], run_id=seed["run_id"],
            run_stage_id=seed["stage_research_id"],
            context={"prompt": "alpha send", "agent_public_id": seed["alpha_public_id"]},
        )
        beta_attempt = store.publish_stage_attempt(
            organization_id=seed["organization_id"], project_id=seed["project_id"], run_id=seed["run_id"],
            run_stage_id=seed["stage_draft_id"],
            context={"prompt": "beta receive", "agent_public_id": seed["beta_public_id"]},
            required_inputs=[{"from_agent_public_id": seed["alpha_public_id"], "marker": "alpha-value-42"}],
        )
        for _ in range(400):
            with engine.connect() as conn:
                status = conn.execute(text("SELECT status FROM project_routine_stage_attempts WHERE id=:id"), {"id": uuid.UUID(alpha_attempt["attempt_id"])}).scalar_one()
            if status == "succeeded":
                break
            time.sleep(0.05)
        else:
            raise RuntimeError(f"alpha attempt did not succeed: {status}")

        marker = work / "beta" / "beta_fetched.marker"
        for _ in range(400):
            if marker.exists():
                break
            time.sleep(0.05)
        else:
            raise RuntimeError("beta did not fetch message")
        # Kill beta daemon after fetched-only native interruption; durable active attempt/pending remains.
        beta_proc = next(proc for role, proc, *_ in processes if role == "beta")
        beta_proc.kill()
        beta_proc.wait(timeout=5)
        # Restart same home/binding config (pair is idempotent because binding exists in SQLite).
        env = os.environ.copy()
        env["PYTHONPATH"] = str(repo / "services/local-runtime/src")
        env["PDO_LOCAL_RUNTIME_HOME"] = str(work / "beta")
        log_path = work / "beta" / "daemon-restart.log"
        log2 = log_path.open("w", encoding="utf-8")
        restarted = subprocess.Popen([companion_python, driver, str(configs["beta"])], cwd=str(repo / "services/local-runtime"), stdout=log2, stderr=subprocess.STDOUT, env=env)
        logs.append(log2)
        for _ in range(600):
            with engine.connect() as conn:
                status = conn.execute(text("SELECT status FROM project_routine_stage_attempts WHERE id=:id"), {"id": uuid.UUID(beta_attempt["attempt_id"])}).scalar_one()
            if status == "succeeded":
                break
            if restarted.poll() is not None:
                raise RuntimeError(f"beta restart exited: {log_path.read_text(encoding='utf-8')}")
            time.sleep(0.05)
        else:
            raise RuntimeError(f"beta attempt did not succeed after restart: {status}")

        with engine.connect() as conn:
            attempts = conn.execute(text("SELECT id::text, agent_public_id, status, fence FROM project_routine_stage_attempts WHERE run_id=:run ORDER BY attempt_number"), {"run": uuid.UUID(seed["run_id"])}).mappings().all()
            receipts = conn.execute(text("SELECT message_id::text, basis, recipient_agent_public_id FROM project_routine_message_receipts WHERE run_id=:run"), {"run": uuid.UUID(seed["run_id"])}).mappings().all()
            actions = conn.execute(text("SELECT action_id, provenance, outcome, result_ref FROM project_routine_actions WHERE run_id=:run"), {"run": uuid.UUID(seed["run_id"])}).mappings().all()
            messages = conn.execute(text("SELECT id::text, content FROM project_routine_run_messages WHERE run_id=:run"), {"run": uuid.UUID(seed["run_id"])}).mappings().all()
            stages = conn.execute(text("SELECT id::text, stage_key, phase_key, status FROM project_routine_run_stages WHERE run_id=:run ORDER BY stage_order"), {"run": uuid.UUID(seed["run_id"])}).mappings().all()
            run_status = conn.execute(text("SELECT status FROM project_routine_runs WHERE id=:run"), {"run": uuid.UUID(seed["run_id"])}).scalar_one()
        result = {
            "stages": [dict(row) for row in stages],
            "run_status": run_status,
            "attempts": [dict(row) for row in attempts],
            "receipts": [dict(row) for row in receipts],
            "actions": [dict(row) for row in actions],
            "messages": [dict(row) for row in messages],
            "beta_restarted": True,
        }
        print(json.dumps(result, default=str, indent=2))
        assert len([a for a in attempts if a["status"] == "succeeded"]) >= 2
        assert len(stages) == 2 and all(stage["status"] == "completed" for stage in stages)
        assert all(stage["phase_key"] == "research" for stage in stages)
        assert run_status in {"succeeded", "completed"}
        assert any(r["basis"] == "turn_evidence" for r in receipts)
        assert any(a["provenance"] == "verified_host_product" and a["outcome"] == "succeeded" and a["result_ref"] for a in actions)
        assert any(m["content"] == "alpha-value-42" for m in messages)
        return 0
    finally:
        for _, proc, *_ in processes:
            if proc.poll() is None:
                proc.kill()
        try:
            server.should_exit = True
            thread.join(timeout=3)
        except Exception:  # noqa: BLE001, S110
            pass
        for log in logs:
            try:
                log.close()
            except Exception:  # noqa: BLE001, S110
                pass


if __name__ == "__main__":
    raise SystemExit(main())
