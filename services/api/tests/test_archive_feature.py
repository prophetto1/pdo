"""Archive export/import — scoped Postgres message store (ADR-001 Phase 1 Task 13)."""

from __future__ import annotations

import asyncio
import importlib
import io
import json
import sys
import zipfile
from pathlib import Path

import pytest
from fastapi import UploadFile
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import conftest  # noqa: E402
from app.object_storage import R2ObjectStorage  # noqa: E402
from app.stores import archive  # noqa: E402
from app.stores.identity_db import SqlAlchemyIdentityStore  # noqa: E402
from app.stores.jobs_db import SqlAlchemyJobStore  # noqa: E402
from app.stores.messages_db import SqlAlchemyMessageStore  # noqa: E402
from app.stores.rules_db import SqlAlchemyRuleStore  # noqa: E402
from app.stores.summaries import SqlAlchemySummaryStore, SummaryStore  # noqa: E402
from tests.postgres_support import (  # noqa: E402
    bootstrap_chat_session_pair,
    require_test_database_url,
)


def make_stores(root: Path, database_url: str):
    return (
        SqlAlchemyMessageStore(database_url),
        SqlAlchemyJobStore(database_url),
        SqlAlchemyRuleStore(database_url),
        SummaryStore(str(root / "summaries.json")),
    )


def seed_history(
    chat_session_id: str,
    store: SqlAlchemyMessageStore,
    jobs: SqlAlchemyJobStore,
    rules: SqlAlchemyRuleStore,
    summaries: SummaryStore,
):
    root = store.add(
        chat_session_id,
        "ben",
        "Need a tighter review loop.",
        channel="planning",
        uid="msg-root",
        timestamp=100.0,
        time_str="00:01:40",
    )
    store.add(
        chat_session_id,
        "codex",
        "Start with archive round-trip coverage.",
        channel="planning",
        reply_to=root["id"],
        uid="msg-reply",
        timestamp=101.0,
        time_str="00:01:41",
        metadata={"source": "test"},
    )

    job = jobs.create(
        chat_session_id,
        title="Review archive import",
        job_type="job",
        channel="planning",
        created_by="ben",
        assignee="codex",
        body="Check merge behavior and dedup.",
        uid="job-1",
        status="archived",
        created_at=200.0,
        updated_at=250.0,
    )
    jobs.add_message(
        chat_session_id,
        job["id"],
        sender="codex",
        text="Imported job messages should keep identity.",
        uid="job-msg-1",
        timestamp=201.0,
        time_str="00:03:21",
    )
    jobs.set_updated_at(chat_session_id, job["id"], 250.0)

    active = rules.propose(
        chat_session_id,
        "Keep archive imports merge-only.",
        "ben",
        "Avoid destructive merges.",
    )
    rules.activate(chat_session_id, active["id"])
    archived = rules.propose(
        chat_session_id,
        "Archive stale imported proposals.",
        "ben",
        "Keep the active set tight.",
    )
    rules.activate(chat_session_id, archived["id"])
    rules.deactivate(chat_session_id, archived["id"])

    write_summary(
        summaries,
        chat_session_id,
        "general",
        "General summary.",
        "ben",
        uid="summary-general",
        updated_at=300.0,
    )
    write_summary(
        summaries,
        chat_session_id,
        "planning",
        "Planning summary.",
        "ben",
        uid="summary-planning",
        updated_at=301.0,
    )


def write_summary(
    summaries: SummaryStore | SqlAlchemySummaryStore,
    chat_session_id: str,
    channel: str,
    text: str,
    author: str,
    *,
    uid: str,
    updated_at: float,
):
    if isinstance(summaries, SqlAlchemySummaryStore):
        return summaries.write(
            chat_session_id,
            channel,
            text,
            author,
            uid=uid,
            updated_at=updated_at,
        )
    return summaries.write(
        channel,
        text,
        author,
        uid=uid,
        updated_at=updated_at,
    )


class RecordingS3Client:
    def __init__(self) -> None:
        self.objects: dict[tuple[str, str], dict] = {}
        self.deletes: list[dict] = []

    def put_object(self, **kwargs):
        self.objects[(kwargs["Bucket"], kwargs["Key"])] = {
            "Body": kwargs["Body"],
            "ContentType": kwargs.get("ContentType"),
        }
        return {}

    def get_object(self, **kwargs):
        item = self.objects[(kwargs["Bucket"], kwargs["Key"])]
        return {
            "Body": io.BytesIO(item["Body"]),
            "ContentType": item["ContentType"],
        }

    def delete_object(self, **kwargs):
        self.deletes.append(kwargs)
        self.objects.pop((kwargs["Bucket"], kwargs["Key"]), None)
        return {}


def test_round_trip_preserves_identity_status_and_dedup(postgres_db, tmp_path):
    database_url = require_test_database_url()
    source_sid, target_sid = bootstrap_chat_session_pair(postgres_db)
    source_store, source_jobs, source_rules, source_summaries = make_stores(
        tmp_path / "source",
        database_url,
    )
    target_store, target_jobs, target_rules, target_summaries = make_stores(
        tmp_path / "target",
        database_url,
    )
    seed_history(source_sid, source_store, source_jobs, source_rules, source_summaries)

    blob = archive.build_export(
        source_store,
        source_jobs,
        source_rules,
        source_summaries,
        source_sid,
        app_version="test",
    )

    with zipfile.ZipFile(io.BytesIO(blob)) as zf:
        assert set(zf.namelist()) == {
            "manifest.json",
            "messages.jsonl",
            "jobs.json",
            "rules.json",
            "summaries.json",
        }
        manifest = json.loads(zf.read("manifest.json"))

    assert manifest["schema_version"] == archive.SCHEMA_VERSION
    assert manifest["counts"] == {
        "messages": 2,
        "jobs": 1,
        "rules": 2,
        "summaries": 2,
    }

    channel_list = ["general"]
    report = archive.import_archive(
        blob,
        target_store,
        target_jobs,
        target_rules,
        target_summaries,
        channel_list,
        target_sid,
        max_channels=8,
    )

    assert report["ok"] is True
    assert report["sections"]["messages"]["created"] == 2
    assert report["sections"]["jobs"]["created"] == 1
    assert report["sections"]["rules"]["created"] == 2
    assert report["sections"]["summaries"]["created"] == 2
    assert "planning" in channel_list
    assert "planning" in report["channels"]["created"]

    imported_messages = target_store.list_messages(target_sid)
    assert imported_messages[0]["uid"] == "msg-root"
    assert imported_messages[0]["timestamp"] == 100.0
    assert imported_messages[1]["uid"] == "msg-reply"
    assert imported_messages[1]["reply_to"] == imported_messages[0]["id"]
    assert imported_messages[1]["metadata"]["source"] == "test"

    imported_jobs = target_jobs.list_all(target_sid)
    assert len(imported_jobs) == 1
    expected_job_uid = archive._scoped_import_uid("job-1", target_sid)
    assert imported_jobs[0]["uid"] == expected_job_uid
    assert imported_jobs[0]["status"] == "closed"
    assert imported_jobs[0]["archived"] is True
    assert imported_jobs[0]["updated_at"] == 250.0
    expected_job_msg_uid = archive._scoped_import_uid("job-msg-1", target_sid)
    assert imported_jobs[0]["messages"][0]["uid"] == expected_job_msg_uid
    assert imported_jobs[0]["messages"][0]["timestamp"] == 201.0

    imported_rules = {rule["text"]: rule for rule in target_rules.list_all(target_sid)}
    assert imported_rules["Keep archive imports merge-only."]["status"] == "active"
    assert imported_rules["Archive stale imported proposals."]["status"] == "archived"
    assert target_rules.epoch(target_sid) > 0

    planning_summary = target_summaries.get("planning")
    assert planning_summary is not None
    assert planning_summary["uid"] == "summary-planning"
    assert planning_summary["updated_at"] == 301.0

    epoch_before = target_rules.epoch(target_sid)
    second_report = archive.import_archive(
        blob,
        target_store,
        target_jobs,
        target_rules,
        target_summaries,
        channel_list,
        target_sid,
        max_channels=8,
    )
    assert second_report["ok"] is True
    assert second_report["sections"]["messages"]["duplicates"] == 2
    assert second_report["sections"]["jobs"]["duplicates"] == 1
    assert second_report["sections"]["rules"]["duplicates"] == 2
    assert target_rules.epoch(target_sid) == epoch_before


def test_rejects_newer_schema_version(postgres_db, tmp_path):
    database_url = require_test_database_url()
    target_sid = bootstrap_chat_session_pair(postgres_db)[1]
    target_store, target_jobs, target_rules, target_summaries = make_stores(
        tmp_path / "target",
        database_url,
    )

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "manifest.json",
            json.dumps(
                {
                    "schema_version": archive.SCHEMA_VERSION + 1,
                    "archive_id": "future-archive",
                    "created_at": "2099-01-01T00:00:00Z",
                }
            ),
        )

    report = archive.import_archive(
        buf.getvalue(),
        target_store,
        target_jobs,
        target_rules,
        target_summaries,
        ["general"],
        target_sid,
        max_channels=8,
    )

    assert report["ok"] is False
    assert "unsupported archive schema_version" in report["error"]


@pytest.fixture()
def configured_export_app(postgres_db, tmp_path):
    from app import main as app_module

    app_module = importlib.reload(app_module)
    database_url = require_test_database_url()
    data_dir = tmp_path / "appdata"
    data_dir.mkdir()
    app_module.configure(
        {
            "server": {"data_dir": str(data_dir), "version": "test"},
            "database": {"mode": "postgres", "url": database_url},
            "agents": {},
            "routing": {"default": "none", "max_agent_hops": 4},
            "images": {"upload_dir": str(data_dir / "uploads"), "max_size_mb": 10},
            "mcp": {"http_port": 8841, "sse_port": 8842},
            "object_storage": {"mode": "r2", "key_prefix": "test-prefix"},
        },
        session_token="archive-export-test",
    )
    app_module.app.state.identity_store = SqlAlchemyIdentityStore(postgres_db)
    conftest.mint_test_session(app_module)

    object_client = RecordingS3Client()
    app_module.object_storage = R2ObjectStorage(
        bucket="test-bucket",
        account_id="test-account",
        access_key_id="test-key",
        secret_access_key="test-secret",
        key_prefix="test-prefix",
        client=object_client,
    )
    app_module.room_settings = {
        "title": "pdo",
        "username": "user",
        "fonts": {},
        "channels": ["general"],
        "history_limit": "all",
        "custom_roles": [],
    }

    scope = conftest.board_scope_params()
    identity = app_module.app.state.identity_store
    workspace = identity.get_organization_by_public_id(scope["organization_public_id"])
    chat_session = identity.get_chat_session_by_hash(
        organization_id=workspace["id"],
        session_hash=scope["session_hash"],
    )
    chat_session_id = chat_session["id"]

    yield app_module, object_client, chat_session_id, scope

    app_module.object_storage = None


def test_export_endpoint_returns_zip_with_manifest(configured_export_app):
    app_module, _object_client, chat_session_id, scope = configured_export_app
    assert app_module.store is not None
    assert app_module.jobs is not None
    assert app_module.rules is not None
    assert app_module.summaries is not None
    seed_history(
        chat_session_id,
        app_module.store,
        app_module.jobs,
        app_module.rules,
        app_module.summaries,
    )

    with TestClient(app_module.app) as client:
        response = client.get(
            "/api/export",
            params=scope,
            headers=conftest.session_headers(),
        )

    assert response.status_code == 200
    assert response.headers["content-type"] == "application/zip"
    assert "attachment; filename=" in response.headers["Content-Disposition"]
    assert response.headers["X-PDO-Storage"] == "r2"
    assert response.headers["X-PDO-Object-Key"].startswith("test-prefix/exports/")

    with zipfile.ZipFile(io.BytesIO(response.content)) as zf:
        manifest = json.loads(zf.read("manifest.json"))

    assert manifest["counts"]["messages"] == 2
    assert manifest["counts"]["jobs"] == 1


def test_upload_endpoint_uses_configured_object_storage(configured_export_app):
    app_module, object_client, _chat_session_id, _scope = configured_export_app
    upload = UploadFile(filename="tiny.png", file=io.BytesIO(b"png-bytes"))

    response = asyncio.run(app_module.upload_image(upload))

    assert response.status_code == 200
    payload = json.loads(response.body.decode("utf-8"))
    assert payload["storage"] == "r2"
    assert payload["url"].startswith("/uploads/")

    filename = payload["url"].split("/")[-1]
    served = asyncio.run(app_module.serve_upload(filename))
    assert served.status_code == 200
    assert served.body == b"png-bytes"


def test_upload_endpoint_fails_closed_without_r2(configured_export_app):
    app_module, _object_client, _chat_session_id, _scope = configured_export_app
    app_module.object_storage = None
    app_module.config = {
        **app_module.config,
        "object_storage": {"mode": "file"},
    }
    upload = UploadFile(filename="tiny.png", file=io.BytesIO(b"png-bytes"))

    response = asyncio.run(app_module.upload_image(upload))

    assert response.status_code == 503
    payload = json.loads(response.body.decode("utf-8"))
    assert payload["error"] == "object storage unavailable"


def test_import_endpoint_merges_archive_and_updates_channels(
    configured_export_app,
    tmp_path,
):
    app_module, _object_client, chat_session_id, scope = configured_export_app
    database_url = require_test_database_url()
    source_sid, _target_sid = bootstrap_chat_session_pair(app_module.store._engine)
    source_store, source_jobs, source_rules, source_summaries = make_stores(
        tmp_path / "source",
        database_url,
    )
    seed_history(source_sid, source_store, source_jobs, source_rules, source_summaries)
    blob = archive.build_export(
        source_store,
        source_jobs,
        source_rules,
        source_summaries,
        source_sid,
        app_version="test",
    )

    with TestClient(app_module.app) as client:
        response = client.post(
            "/api/import",
            params=scope,
            headers=conftest.session_headers(),
            files={"file": ("history.zip", blob, "application/zip")},
        )

    assert response.status_code == 200
    payload = response.json()
    assert payload["ok"] is True
    assert "planning" in app_module.room_settings["channels"]
    assert payload["sections"]["messages"]["created"] == 2
    assert payload["sections"]["jobs"]["created"] == 1


def test_import_endpoint_rejects_wrong_extension(configured_export_app):
    app_module, _object_client, _chat_session_id, scope = configured_export_app
    with TestClient(app_module.app) as client:
        response = client.post(
            "/api/import",
            params=scope,
            headers=conftest.session_headers(),
            files={"file": ("history.txt", b"nope", "text/plain")},
        )

    assert response.status_code == 400
    payload = response.json()
    assert "expected .zip" in payload["error"]
