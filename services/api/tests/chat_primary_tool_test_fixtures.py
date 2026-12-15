"""Protected generated PostgreSQL lifecycle; no product configuration or fallback."""
from __future__ import annotations

import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import unittest
from urllib.parse import urlparse, unquote
import uuid


def run_postgres() -> int:
    from alembic.config import Config
    from alembic.script import ScriptDirectory
    from sqlalchemy import create_engine, text
    from scripts.supabase_test_database import _admin_url, build_test_database_url, create_test_database, drop_test_database, validate_test_database_name
    from tests.postgres_support import require_test_database_url
    # The child may be launched through Windows PowerShell with a legacy code
    # page. A diagnostic character must never erase the suite and its receipts.
    sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")

    # Only the explicitly released protected Supabase subprocess lane. Both unchanged
    # guards reject product databases and transaction poolers independently.
    base = os.environ.get("PDO_TEST_DATABASE_ADMIN_URL")
    name = "pdo_test_file_tool_" + uuid.uuid4().hex
    outcome = dict(lane="supabase-direct", generated_database=name, manager_guard=False,
        independent_guard=False, created=False, migrated=False, tests_passed=False, cleanup="not_created")
    keys = ("PDO_TEST_DATABASE_URL", "PDO_DATABASE_URL", "PDO_MIGRATION_DATABASE_URL", "PGCONNECT_TIMEOUT")
    previous = {k: os.environ.get(k) for k in keys}
    stage, failed = "credential", False
    def redacted(value):
        if base:
            parsed = urlparse(base)
            for secret in (base, parsed.password, unquote(parsed.password or ""), parsed.username, parsed.hostname):
                if secret:
                    value = value.replace(secret, "[redacted]")
        return re.sub(r"postgres(?:ql)?[^\s]*://[^\s]+", "[redacted-database-url]", value)
    try:
        if not base or os.environ.get("PDO_TEST_DATABASE_LANE", "").strip():
            raise RuntimeError("protected direct Supabase lane required")
        if os.environ.get("PYTEST_ADDOPTS") or os.environ.get("PYTEST_PLUGINS"):
            raise RuntimeError("ambient test injection rejected")
        os.environ["PGCONNECT_TIMEOUT"] = "10"
        stage = "head"
        service = Path(__file__).resolve().parents[1]
        cfg = Config(str(service / "alembic.ini"))
        cfg.set_main_option("script_location", str(service / "migrations"))
        if ScriptDirectory.from_config(cfg).get_heads() != ["20261204_0058"]:
            raise RuntimeError("released migration head changed")
        stage = "guards"
        validate_test_database_name(name)
        target = build_test_database_url(base, name, lane="")
        outcome["manager_guard"] = True
        os.environ["PDO_TEST_DATABASE_URL"] = target
        require_test_database_url()
        outcome["independent_guard"] = True
        stage = "create"
        create_test_database(base, name, lane="")  # refuses an existing name
        outcome["created"] = True
        for key in keys[:3]:
            os.environ[key] = target
        stage = "migrate"
        migration = subprocess.run([sys.executable, "-B", "-m", "alembic", "upgrade", "head"],
            cwd=service, env=os.environ.copy(), capture_output=True, text=True, timeout=180)
        outcome["migration_exit"] = migration.returncode
        if migration.returncode:
            raise RuntimeError("generated migration failed")
        outcome["migrated"] = True
        outcome["migration_head"] = "20261204_0058"
        stage = "tests"
        # The schema roundtrips require a fresh, sole-owner database. General
        # pytest CI shares one throwaway database across modules and exercises
        # all ordinary ownership and journey test methods there.
        from tests import test_chat_primary_tool_postgres as cases
        suite = unittest.TestSuite()
        for method in ("generated_0000_upgrade_preserves_populated_legacy_queue_and_r13",
                       "generated_000_migration_roundtrip_legacy_and_downgrade_concurrency"):
            case = cases.ToolJourneyPostgresTests(method)
            case.generated_database = name
            suite.addTest(case)
        suite.addTests(unittest.defaultTestLoader.loadTestsFromModule(cases))
        stream = io.StringIO()
        # Capture both diagnostic prints and unittest output before redaction.
        from contextlib import redirect_stdout, redirect_stderr
        console = sys.stdout
        class RecordedCase(unittest.TextTestResult):
            def startTest(self, test):
                super().startTest(test)
                print("PDO_CASE_BEGIN " + test.id(), file=console, flush=True)
            def addError(self, test, err):
                super().addError(test, err)
                print("PDO_CASE_ERROR " + test.id() + " " + err[0].__name__, file=console, flush=True)
                print(redacted(self.errors[-1][1]), file=console, flush=True)
            def addFailure(self, test, err):
                super().addFailure(test, err)
                print("PDO_CASE_FAILURE " + test.id(), file=console, flush=True)
                print(redacted(self.failures[-1][1]), file=console, flush=True)
        with redirect_stdout(stream), redirect_stderr(stream):
            result = unittest.TextTestRunner(stream=stream, verbosity=2, resultclass=RecordedCase).run(suite)
        outcome.update(tests_run=result.testsRun, tests_passed=result.wasSuccessful())
        failed = not result.wasSuccessful()
        print(redacted(stream.getvalue()), end="", flush=True)
    except Exception as exc:
        failed = True
        outcome.update(failure_stage=stage, failure_class=type(exc).__name__)
    finally:
        if outcome["created"]:
            try:
                drop_test_database(base, name, lane="")
                verifier = create_engine(_admin_url(base, lane=""), isolation_level="AUTOCOMMIT")
                try:
                    with verifier.connect() as connection:
                        if connection.scalar(text("SELECT EXISTS(SELECT 1 FROM pg_database WHERE datname=:name)"), {"name": name}):
                            raise RuntimeError("generated database remains")
                finally:
                    verifier.dispose()
                outcome["cleanup"] = "dropped_exact_generated_database_verified_absent"
            except Exception as exc:
                failed = True
                outcome.update(cleanup="failed", cleanup_failure_class=type(exc).__name__)
        for key, value in previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
    print(json.dumps(outcome, sort_keys=True))
    return int(failed)




class ToolJourneyFixture:
    """Generated DB owners with a real temporary workspace and no external runtime."""
    def __init__(self, engine, *, clock=None, scope_data=None, acquire_owner=True):
        import hashlib
        import tempfile
        from sqlalchemy.orm import Session
        from app.schemas.tool_results import FileInspectionRequest, ToolOrigin
        from app.scoped_file_tool import ScopedFileToolService
        from app.stores.repository_catalog_db import PlatformRepository, RepositoryAttachment, SqlAlchemyRepositoryCatalogStore, _root_fingerprint
        from app.tool_read_authorization import ToolViewer, ControlledFilePolicy, LockedFileAuthority
        from tests.chat_submission_test_fixtures import SubmissionFixture

        self.fixture = f = SubmissionFixture(engine, scope_data=scope_data)
        self.temp = tempfile.TemporaryDirectory(prefix="pdo-file-journey-")
        self.root = Path(self.temp.name)
        self.content = b"Selected project README for a disposable PDO test.\n"
        (self.root / "README.md").write_bytes(self.content)
        revision = hashlib.sha256(self.content).hexdigest()
        with Session(engine) as db, db.begin():
            repo = db.get(PlatformRepository, uuid.UUID(f.data["repository"]))
            repo.canonical_root = str(self.root)
            repo.root_fingerprint = _root_fingerprint(repo.host_key, self.root)
            repo.status = "ready"
            aid = db.get(RepositoryAttachment, uuid.UUID(f.data["attachment"])).public_id
            rid, host = repo.public_id, repo.host_key
        self.viewer = ToolViewer(f.scope.user_id, f.scope.organization_id, f.scope.project_id, f.scope.chat_session_id,
                                 ToolOrigin(**f.origin.origin()))
        self.instance = {"identity_id":uuid.uuid4().hex, "epoch":1, "actor_id": "agent-fixture", "runtime_session_id": f.runtime["public_id"], "organization_id": f.data["org"],
                         "project_id": f.data["project"], "chat_session_id": f.data["parent"], "name": "Named test agent"}
        self.live = True
        self.request = FileInspectionRequest(type="tool.inspect_file.request", request_id=str(uuid.uuid4()),
            recipient_agent_public_id="agent-fixture", channel="general", resource={"kind": "file_ref", "repository_public_id": rid,
            "repository_attachment_public_id": aid, "path": "README.md", "expected_revision": revision})
        self.repository = SqlAlchemyRepositoryCatalogStore(engine, host_key=host)
        policy = ControlledFilePolicy(frozenset(((rid, aid, "README.md", revision),)))
        authority = LockedFileAuthority(config={}, policy=policy, channels=lambda: ("general",),
                                         sessions=lambda viewer, actor, runtime: self.live and self.instance["runtime_session_id"] == runtime,
                                         host_key=host)
        self.published = []
        self.service = ScopedFileToolService(queue=f.queue, messages=f.messages, authority=authority,
                        repository_store=self.repository, instances=lambda *_: [self.instance] if self.live else [],
                        publish=lambda event, message, dispatch: self.published.append((event, message, dispatch)),
                        **({"clock": clock} if clock else {}))
        if not self.service.queue.file_tool_schema_ready():
            self.temp.cleanup()
            raise RuntimeError("Generated tool schema not ready")
        self.service.schema_ready = True
        self.service.stopping = False
        if acquire_owner and not self.service.owner.acquire(lambda *_: None):
            self.temp.cleanup()
            raise RuntimeError("Generated tool owner not acquired")

    def close(self, test_chats=()):
        self.service.stopping = True
        self.service.executor.shutdown(wait=True, cancel_futures=True)
        try:
            if self.service.owner.ready and test_chats:
                self._settle_owned_test_chats(test_chats)
        finally:
            if self.service.owner.ready:
                self.service.owner.release()
            self.temp.cleanup()

    def _settle_owned_test_chats(self, test_chats):
        """Finish only this test's known open tickets; preserve every history row.

        The generated database is shared by all methods, while each scenario may
        choose its own clock. One test's capacity or future fixture timestamp
        must not poison an independent case running on a different clock.
        """
        from datetime import datetime
        from sqlalchemy import select, text
        from sqlalchemy.orm import Session
        from app.stores.agent_queue import AgentRuntimeQueueItem as Row, TOOL_ACTIVE
        service=self.service
        query=service.queue.tool_query().where(Row.chat_session_id.in_(tuple(test_chats)),text(TOOL_ACTIVE))
        with Session(service.engine) as db:
            live=[(str(row.id),service.queue.decode_file_tool(row)) for row in db.scalars(query)]
        original_clock=service.clock
        try:
            for delivery,env in live:
                latest=datetime.fromisoformat(env.events[-1].event.occurred_at.replace("Z","+00:00")).timestamp()
                service.clock=lambda db,floor=latest:max(original_clock(db),floor)
                action="recover" if env.state["phase"]=="active_lease" and env.state["lease_owner_epoch"]!=service.owner.epoch else "stop"
                service._step(delivery,action)
        finally:
            service.clock=original_clock
        with Session(service.engine) as db:
            if db.scalar(select(Row.id).where(Row.chat_session_id.in_(tuple(test_chats)),text(TOOL_ACTIVE)).limit(1)):
                raise AssertionError("A generated test's own active ticket did not settle")


def seed_projection_history(engine, service, fixtures, *, first):
    """Bulk historical fixture with real FKs, DTOs and counters in two scopes."""
    from datetime import datetime, timezone
    from dataclasses import asdict
    from app.schemas.tool_results import FileToolIssuance, FileToolEnvelope, ProjectionMarker, StoredToolEvent, projection_uuid
    from app.runtime.tool_deadlines import ToolState, advance
    from app.tool_read_authorization import normalize_inspection_for_lookup
    from app.stores.agent_queue import AgentRuntimeQueueItem as Row, _tool_event
    from app.stores.identity_db import ChatSession, ChatMessage
    pending = []
    for parity,f in enumerate(fixtures):
        viewer=f.viewer
        with service.owner.transaction() as (db, owned):
            chat=db.get(ChatSession,viewer.chat_session_id,with_for_update=True)
            rows, messages = [], []
            for index in range(parity,180,2):
                timestamp=first+index
                when=datetime.fromtimestamp(timestamp,timezone.utc)
                source_id,uid,reqid,call,delivery=(uuid.uuid4() for _ in range(5))
                request=f.request.model_copy(update={"request_id":str(reqid)})
                issuance=FileToolIssuance(tool_call_id=str(call), project_id=str(viewer.project_id),
                      project_session_id=f.fixture.data["catalog"], origin=viewer.origin, request=request,
                      repository_id=f.fixture.data["repository"],repository_attachment_id=f.fixture.data["attachment"])
                sequence=chat.next_message_sequence
                chat.next_message_sequence+=1
                messages.append(ChatMessage(id=source_id,chat_session_id=viewer.chat_session_id,sequence=sequence,role="user",
                      author_user_id=viewer.issuer_id,content="Inspect README.md",created_at=when,metadata_json=json.dumps({
                      "uid":str(uid),"sender":"user","text":"Inspect README.md","channel":"general","type":"message"})))
                row=Row(id=delivery,organization_id=viewer.organization_id,chat_session_id=viewer.chat_session_id,
                    agent_name=request.recipient_agent_public_id,channel="general",created_at=timestamp,status="acked",acked_at=timestamp,
                    file_tool_version=1,file_tool_request_id=reqid,file_tool_request_digest=normalize_inspection_for_lookup(request,str(viewer.issuer_id),viewer.origin),
                    file_tool_original_issuer_user_id=viewer.issuer_id,file_tool_issuer_user_id=viewer.issuer_id,
                    file_tool_original_source_message_db_id=source_id,file_tool_source_message_db_id=source_id,
                    file_tool_source_message_uid=uid,file_tool_source_message_sequence=sequence,file_tool_runtime_session_id=f.instance["runtime_session_id"])
                queued=ToolState.accepted(timestamp)
                end=advance(queued,action="cancel",now=timestamp+1,epoch=service.owner.epoch,expected_version=1)
                start_event,end_event=_tool_event(row,issuance,queued,timestamp),_tool_event(row,issuance,end,timestamp+1)
                if index<54:
                    pending.append((timestamp,delivery,source_id))
                    marker=ProjectionMarker.empty(None)
                elif index%3:
                    marker=ProjectionMarker.empty("authority_revoked")
                else:
                    mid=projection_uuid(end_event.event_id)
                    marker=ProjectionMarker(status="written",reason=None,message_db_id=str(mid),message_uid=end_event.event_id,
                                            message_sequence=chat.next_message_sequence)
                    chat.next_message_sequence+=1
                    messages.append(ChatMessage(id=mid,chat_session_id=viewer.chat_session_id,sequence=marker.message_sequence,
                         role="system",content="File inspection cancelled.",created_at=when,metadata_json=json.dumps({
                         "uid":end_event.event_id,"sender":"system","text":"File inspection cancelled.","type":"system","channel":"general",
                         "metadata":{"inspection_request_id":end_event.inspection_request_id,"tool_call_id":end_event.tool_call_id,
                                     "delivery_id":end_event.delivery_id,"event_id":end_event.event_id}})))
                env=FileToolEnvelope(schema="pdo.file-tool-state.v1",issuance=issuance,state=asdict(end),events=[
                      StoredToolEvent(event=start_event,projection=ProjectionMarker.empty("nonterminal")),
                      StoredToolEvent(event=end_event,projection=marker)])
                row.payload={"pdo_file_tool_v1":env.model_dump(by_alias=True)}
                service.queue.decode_file_tool(row)
                rows.append(row)
            db.add_all(messages)
            db.flush()
            db.add_all(rows)
            db.flush()
    return sorted(pending)


if __name__ == "__main__":
    raise SystemExit(run_postgres())
