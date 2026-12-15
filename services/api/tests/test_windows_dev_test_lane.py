"""Unit contracts for the Windows Dev test lane receipts, locks, manifests and classifier."""
from __future__ import annotations

import json
import hashlib
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
import uuid
import xml.etree.ElementTree as ET

import pytest

from scripts import pdo_test_run_receipt as lane
from scripts import classify_pdo_gate_results as classifier
from scripts import supabase_test_database as manager
from tests import postgres_support


REPO = Path(__file__).resolve().parents[3]


def _new_run(tmp_path: Path) -> tuple[Path, str]:
    run_id = "test-run-" + uuid.uuid4().hex[:8]
    run_dir = tmp_path / run_id
    lane.init_run(run_dir, run_id, lane.WINDOWS_DEV_POOLER_LANE, "profile:windows-dev-db-gate")
    return run_dir, run_id


def _child_update(repo: Path, run_dir: Path, name: str) -> subprocess.Popen:
    code = (
        "import sys; sys.path.insert(0, sys.argv[1]); "
        "from scripts import pdo_test_run_receipt as r; "
        "r.register_database_intent(__import__('pathlib').Path(sys.argv[2]), sys.argv[3], 'test')"
    )
    return subprocess.Popen(
        [sys.executable, "-c", code, str(repo / "services" / "api"), str(run_dir), name],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )


def test_live_run_lock_blocks_recovery_but_allows_child_receipt_updates(tmp_path):
    run_dir, run_id = _new_run(tmp_path)
    lock = lane.LiveRunLock(run_dir)
    lock.acquire(blocking=False)
    try:
        # Authorized child updates use only the short update mutex and succeed under the live lock.
        child = _child_update(REPO, run_dir, "pdo_test_child_update_1234")
        stdout, stderr = child.communicate(timeout=20)
        assert child.returncode == 0, stderr
        receipt = lane.load_receipt(run_dir)
        assert "pdo_test_child_update_1234" in receipt["databases"]

        # External recovery must refuse while the live-run lock is held, with zero DB work.
        code = (
            "import json,sys,pathlib; sys.path.insert(0, sys.argv[1]); "
            "from scripts import pdo_test_run_receipt as r; "
            "code, summary = r.recover_receipt(pathlib.Path(sys.argv[2])); "
            "print(json.dumps(summary)); raise SystemExit(code)"
        )
        recover = subprocess.run(
            [sys.executable, "-c", code, str(REPO / "services" / "api"), str(run_dir / "receipt.json")],
            capture_output=True, text=True, timeout=20,
        )
        assert recover.returncode == 1
        summary = json.loads(recover.stdout)
        assert summary["status"] == "blocked_handoff"
        assert summary["reason"] == "active_run_lock_held"
        assert summary["databases"] == []
    finally:
        lock.release()


def test_simultaneous_child_updates_preserve_every_receipt_entry(tmp_path):
    run_dir, _run_id = _new_run(tmp_path)
    lock = lane.LiveRunLock(run_dir)
    lock.acquire(blocking=False)
    try:
        names = [f"pdo_test_concurrent_{index}_{uuid.uuid4().hex[:8]}" for index in range(4)]
        children = [_child_update(REPO, run_dir, name) for name in names]
        for child in children:
            stdout, stderr = child.communicate(timeout=30)
            assert child.returncode == 0, stderr
        receipt = lane.load_receipt(run_dir)
        assert set(receipt["databases"]) == set(names)
    finally:
        lock.release()


def test_ambiguous_untagged_database_is_blocked_handoff_not_adopted(tmp_path):
    run_dir, run_id = _new_run(tmp_path)
    name = "pdo_test_ambiguous_1234"
    lane.register_database_intent(run_dir, name)
    entry = lane.get_database_entry(run_dir, name)
    with pytest.raises(lane.BlockedHandoff) as exc:
        lane._assert_owned(entry, "pdo_test_admin", None, "pdo_test_admin", lane.expected_tag(lane.load_receipt(run_dir)))
    assert exc.value.reason == "ambiguous_untagged_post_create"
    with pytest.raises(lane.BlockedHandoff) as exc:
        lane._assert_owned(entry, "pdo_test_admin", "pdo-test-run:other", "pdo_test_admin", lane.expected_tag(lane.load_receipt(run_dir)))
    assert exc.value.reason == "foreign_tag"
    with pytest.raises(lane.BlockedHandoff) as exc:
        lane._assert_owned(entry, "someone_else", "pdo-test-run:x", "pdo_test_admin", lane.expected_tag(lane.load_receipt(run_dir)))
    assert exc.value.reason == "owner_mismatch"


def _write_synthetic_artifacts(root: Path, *, generated_present: bool = True):
    root.mkdir(parents=True, exist_ok=True)
    suite = ET.Element("testsuite", tests="1", failures="0", errors="0", skipped="0")
    ET.SubElement(suite, "testcase", classname="tests.test_demo", name="test_ok")
    junit = root / "pytest-results.xml"
    ET.ElementTree(suite).write(junit, encoding="utf-8", xml_declaration=True)
    empty_deselected = []
    collection = {
        "selection": "profile:windows-dev-db-gate",
        "node_count": 1,
        "nodes": [{"nodeid": "tests/test_demo.py::test_ok", "classname": "tests.test_demo", "name": "test_ok"}],
        "nodes_sha256": lane.hashlib.sha256(
            json.dumps([{"nodeid": "tests/test_demo.py::test_ok", "classname": "tests.test_demo", "name": "test_ok"}],
                       sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest(),
        "deselected_count": 0,
        "deselected_nodeids": empty_deselected,
        "deselected_sha256": lane.hashlib.sha256(b"[]").hexdigest(),
        "collected_before_selection_count": 1,
        "collection_finalized": True,
        "positional_test_targets": [],
        "keyword_expression": "",
        "mark_expression": "",
    }
    (root / "collection.json").write_text(json.dumps(collection), encoding="utf-8")
    receipt = {
        "schema_version": "pdo.test-run-receipt.v1",
        "run_id": "synthetic",
        "lane": "windows-dev-pooler",
        "selection": "profile:windows-dev-db-gate",
        "started_at": "2026-12-15T05:00:00Z",
        "updated_at": "2026-12-15T05:00:00Z",
        "databases": {
            "pdo_test_demo_1234": {
                "name": "pdo_test_demo_1234",
                "purpose": "test",
                "state": "dropped_verified_absent",
                "tag": "pdo-test-run:synthetic",
            }
        },
    }
    receipt_path = root / "receipt.json"
    receipt_path.write_text(json.dumps(receipt, sort_keys=True), encoding="utf-8")
    manifest = {
        "api_evidence_manifest_sha256": "a" * 64,
        "full_candidate_manifest_sha256": "b" * 64,
        "generated_test_inputs_sha256": ("c" if generated_present else "d") * 64,
        "generated_test_inputs": {"schema": "pdo.generated-test-inputs.v1", "entries": [
            {"path": lane.GENERATED_TEST_INPUTS[0], "present": generated_present, "size": 5 if generated_present else None,
             "sha256": "e" * 64 if generated_present else None}
        ]},
    }
    start = root / "candidate-start.json"
    end = root / "candidate-end.json"
    start.write_text(json.dumps(manifest, sort_keys=True), encoding="utf-8")
    end.write_bytes(start.read_bytes())
    result = {
        "run_id": "synthetic", "lane": "windows-dev-pooler", "phase": "complete",
        "selection": "profile:windows-dev-db-gate", "pytest_started": True, "pytest_finished": True,
        "collection_complete": True, "receipt_finalized": True, "db_receipt_finalized": True,
        "pytest_exit_code": 0, "collected_test_count": 1, "executed_test_count": 1,
        "expected_test_count": 1, "observed_failures": 0, "observed_errors": 0,
        "junit_sha256": lane.hashlib.sha256(junit.read_bytes()).hexdigest(),
        "junit_size": junit.stat().st_size,
        "api_evidence_manifest_sha256": manifest["api_evidence_manifest_sha256"],
        "full_candidate_manifest_sha256": manifest["full_candidate_manifest_sha256"],
        "generated_test_inputs_sha256": manifest["generated_test_inputs_sha256"],
        "start_manifest_sha256": lane.hashlib.sha256(start.read_bytes()).hexdigest(),
        "end_manifest_sha256": lane.hashlib.sha256(start.read_bytes()).hexdigest(),
        "db_receipt_sha256": lane.hashlib.sha256(receipt_path.read_bytes()).hexdigest(),
        "db_receipt_run_id": "synthetic", "db_receipt_lane": "windows-dev-pooler",
        "db_receipt_selection": "profile:windows-dev-db-gate", "db_receipt_schema_version": "pdo.test-run-receipt.v1",
        "ready_for_classification": True,
    }
    result_path = root / "result.json"
    result_path.write_text(json.dumps(result), encoding="utf-8")
    return result_path, junit, json.loads(start.read_text()), start, end, receipt_path


def test_alembic_url_escaping_uses_safe_config_seam():
    from alembic.config import Config
    from tests import postgres_support

    urls = [
        "postgresql://user:p%40ss@example.test:5432/pdo_test_demo?sslrootcert=C%3A/ca.crt",
        "postgresql://user:p%40ss%25word%3A@example.test/db?x=100%25&y=%2F%3D%26%3F%23",
        "postgresql://user:" + "".join(f"%{i:02X}" for i in range(256)) + "@example.test/db",
        "postgresql://user:p%25%25word@example.test/db?q=%25&r=%%&s=%s&t=%(foo)s",
    ]
    for url in urls:
        assert postgres_support.escape_alembic_config_url(url) == url.replace("%", "%%")
        cfg = Config(str(REPO / "services" / "api" / "alembic.ini"))
        postgres_support.set_alembic_database_url(cfg, url)
        assert cfg.get_main_option("sqlalchemy.url") == url


def test_redaction_preserves_failure_identity_without_credentials(tmp_path, monkeypatch):
    secret_url = "postgresql://pdo_user:supersecretpass@db.example.test:5432/pdo_test_redact?sslmode=verify-full"
    monkeypatch.setenv("PDO_TEST_DATABASE_URL", secret_url)
    junit = tmp_path / "pytest-results.xml"
    suite = ET.Element("testsuite", tests="1", failures="1", errors="0", skipped="0")
    case = ET.SubElement(suite, "testcase", classname="tests.test_demo", name="test_secret_failure")
    failure = ET.SubElement(case, "failure", message=f"AssertionError: boom {secret_url}", type="AssertionError")
    failure.text = f"E   AssertionError: boom\\n{secret_url}\\n"
    ET.ElementTree(suite).write(junit, encoding="utf-8", xml_declaration=True)
    raw_out = tmp_path / "stdout.raw.log"
    raw_err = tmp_path / "stderr.raw.log"
    safe_out = tmp_path / "stdout.log"
    safe_err = tmp_path / "stderr.log"
    raw_out.write_text(f"identity line\\n{secret_url}\\n", encoding="utf-8")
    raw_err.write_text(f"stderr identity line\\n{secret_url}\\n", encoding="utf-8")

    summary = lane.redact_artifacts(junit, raw_out, safe_out, raw_err, safe_err)

    assert summary["junit_redacted"] is True
    assert not raw_out.exists() and not raw_err.exists()
    for path in (junit, safe_out, safe_err):
        text = path.read_text(encoding="utf-8")
        assert "supersecretpass" not in text
        assert "db.example.test" not in text
        assert "[REDACTED_DATABASE_URL]" in text
    parsed = ET.parse(junit).getroot()
    preserved = next(parsed.iter("testcase"))
    assert preserved.get("classname") == "tests.test_demo"
    assert preserved.get("name") == "test_secret_failure"
    assert preserved.find("failure") is not None
    assert "identity line" in safe_out.read_text(encoding="utf-8")
    assert "stderr identity line" in safe_err.read_text(encoding="utf-8")


@pytest.mark.skipif(os.name != "nt", reason="Exercises the Windows PowerShell pytest runner")
def test_failing_pytest_capture_propagates_nonzero_and_redacts_logs(tmp_path):
    secret_url = "postgresql://pdo_user:supersecretpass@db.example.test:5432/pdo_test_redact?sslmode=verify-full"
    test_file = tmp_path / "test_failing_capture.py"
    test_file.write_text(
        "def test_failing_capture_marker():\n"
        "    print('stdout marker " + secret_url + "')\n"
        "    raise AssertionError('failure marker " + secret_url + "')\n",
        encoding="utf-8",
    )
    ps1 = tmp_path / "run_capture.ps1"
    ps1.write_text(
        ". (Join-Path $env:PDO_REDACTION_TEST_REPO 'scripts/dev/pdo-windows-dev-pytest.ps1')\n"
        "$junit = Join-Path $env:PDO_REDACTION_TEST_DIR 'pytest-results.xml'\n"
        "$code = Invoke-PdoWindowsDevPytest -RepoRoot $env:PDO_REDACTION_TEST_REPO "
        "-RunDirectory $env:PDO_REDACTION_TEST_DIR "
        "-PytestArguments @('-q', '--noconftest', '-p', 'no:cacheprovider', "
        "(\"--junitxml=$junit\"), $env:PDO_REDACTION_TEST_CASE)\n"
        "exit $code\n",
        encoding="utf-8",
    )
    env = dict(os.environ)
    env["PDO_REDACTION_TEST_REPO"] = str(REPO)
    env["PDO_REDACTION_TEST_DIR"] = str(tmp_path)
    env["PDO_REDACTION_TEST_CASE"] = str(test_file)
    env["PDO_TEST_DATABASE_URL"] = secret_url
    env["PDO_TEST_DATABASE_ADMIN_URL"] = secret_url
    completed = subprocess.run(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ps1)],
        env=env, capture_output=True, text=True, timeout=180,
    )
    assert completed.returncode != 0
    stdout_log = tmp_path / "pytest.stdout.log"
    stderr_log = tmp_path / "pytest.stderr.log"
    junit = tmp_path / "pytest-results.xml"
    assert stdout_log.is_file() and stderr_log.is_file() and junit.is_file()
    assert not (tmp_path / "pytest.stdout.raw.log").exists()
    assert not (tmp_path / "pytest.stderr.raw.log").exists()
    for path in (stdout_log, stderr_log, junit):
        text = path.read_text(encoding="utf-8")
        assert "supersecretpass" not in text
        assert "db.example.test" not in text
    assert "test_failing_capture_marker" in junit.read_text(encoding="utf-8")
    assert ET.parse(junit).getroot().find(".//failure") is not None


def test_active_full_suite_callers_use_common_alembic_url_setter(monkeypatch):
    from tests import test_provider_connections_migration as provider_mod

    synthetic_url = "postgresql://user:p%40ss%25word@example.test:5432/pdo_test_demo?sslrootcert=C%3A/ca.crt&x=%25"
    monkeypatch.setenv("PDO_TEST_DATABASE_URL", synthetic_url)
    cfg = provider_mod._alembic_config()
    assert cfg.get_main_option("sqlalchemy.url") == synthetic_url
    script_location = cfg.get_main_option("script_location")
    assert script_location is not None and script_location.replace("\\", "/").endswith("services/api/migrations")
    assert os.environ["PDO_DATABASE_URL"] == synthetic_url
    assert os.environ["PDO_MIGRATION_DATABASE_URL"] == synthetic_url
    # No equivalent unescaped test Alembic URL callsite should survive.
    for path in (REPO / "services" / "api" / "tests").rglob("*.py"):
        if path.name in {"postgres_support.py", "test_windows_dev_test_lane.py"}:
            continue
        text = path.read_text(encoding="utf-8")
        assert 'set_main_option("sqlalchemy.url"' not in text, path
    runtime_source = (REPO / "services" / "api" / "tests" / "test_runtime_invocations_api.py").read_text(encoding="utf-8")
    assert "set_alembic_database_url(alembic_cfg, url)" in runtime_source


def test_malformed_junit_redaction_seals_evidence_and_classifies_no_go(tmp_path, monkeypatch):
    secret_url = "postgresql://pdo_user:supersecretpass@db.example.test:5432/pdo_test_redact?sslmode=verify-full"
    monkeypatch.setenv("PDO_TEST_DATABASE_URL", secret_url)
    root = tmp_path / "run"
    result_path, junit, manifest, start, end, receipt = _write_synthetic_artifacts(root)
    malformed = (
        '<?xml version="1.0" encoding="utf-8"?><testsuites><testsuite tests="1" failures="1">'
        '<testcase classname="tests.test_demo" name="test_truncated_identity">'
        f'<failure message="boom {secret_url}">boom {secret_url}'
    )
    junit.write_text(malformed, encoding="utf-8")
    raw_out = root / "stdout.raw.log"
    raw_err = root / "stderr.raw.log"
    safe_out = root / "stdout.log"
    safe_err = root / "stderr.log"
    raw_out.write_text(f"stdout interruption diagnostic marker {secret_url}\n", encoding="utf-8")
    raw_err.write_text(f"stderr interruption diagnostic marker {secret_url}\n", encoding="utf-8")
    completed = subprocess.run(
        [sys.executable, "-B", "scripts/pdo_test_run_receipt.py", "redact-artifacts",
         "--junit", str(junit),
         "--raw-stdout", str(raw_out), "--safe-stdout", str(safe_out),
         "--raw-stderr", str(raw_err), "--safe-stderr", str(safe_err)],
        cwd=REPO / "services" / "api", env=dict(os.environ), capture_output=True, text=True, timeout=60,
    )
    assert completed.returncode == 2
    summary = json.loads(completed.stdout)
    assert summary["status"] == "interrupted_malformed_junit"
    assert summary["junit_malformed"] is True
    assert summary["raw_logs_removed"] is True
    assert not junit.exists()
    assert not raw_out.exists() and not raw_err.exists()
    assert safe_out.is_file() and safe_err.is_file()
    interrupted = root / "pytest-results.interrupted.redacted.xml"
    interruption_receipt = root / "junit-redaction-interruption.json"
    assert interrupted.is_file() and interruption_receipt.is_file()
    for path in (safe_out, safe_err, interrupted, interruption_receipt):
        text = path.read_text(encoding="utf-8")
        assert "supersecretpass" not in text and "db.example.test" not in text
    assert "stdout interruption diagnostic marker" in safe_out.read_text(encoding="utf-8")
    assert "[REDACTED_DATABASE_URL]" in interrupted.read_text(encoding="utf-8")
    diag = json.loads(interruption_receipt.read_text(encoding="utf-8"))
    assert diag["error_type"] == "ParseError"
    assert diag["raw_junit_sha256"] == hashlib.sha256(malformed.encode("utf-8")).hexdigest()
    assert diag["junit_path_removed"] is True and diag["raw_logs_removed"] is True
    assert "test_truncated_identity" in interrupted.read_text(encoding="utf-8")
    # Missing/invalid sealed JUnit must finalize incomplete and classify NO-GO.
    finalized = lane.finalize_result(
        root, selection="profile:windows-dev-db-gate", pytest_started=True, pytest_finished=True,
        pytest_exit_code=1, start_manifest_path=start, end_manifest_path=end,
        junit_path=junit, db_receipt_finalized=True,
    )
    assert finalized["phase"] == "incomplete" and finalized["ready_for_classification"] is False
    verdict = classifier.classify(
        result_path=result_path, junit_path=junit, collection_path=root / "collection.json",
        start_manifest_path=start, end_manifest_path=end, expected_path=None,
        mode="focused", expected_selection="profile:windows-dev-db-gate", db_receipt_path=receipt,
    )
    assert verdict["verdict"] == "NO-GO"
    assert any("invalid_junit" in reason for reason in verdict["reasons"])


FULL_EXPECTED_FIXTURE = REPO / "services" / "api" / "tests" / "fixtures" / "windows-api-gate-expected-failures.v1.json"


def _run_repo_collection(output_path: Path, extra_args: tuple[str, ...] = ()):
    env = dict(os.environ)
    synthetic_url = "postgresql://collection_guard:collection_guard_not_a_secret@127.0.0.1:55439/pdo_test_collection_guard"
    env.update({
        "PDO_TEST_DATABASE_LANE": "ci-container",
        "PDO_TEST_DATABASE_URL": synthetic_url,
        "PDO_DATABASE_URL": synthetic_url,
        "PDO_MIGRATION_DATABASE_URL": synthetic_url,
        "PDO_GATE_COLLECTION_PATH": str(output_path),
        "PDO_GATE_SELECTION": "full",
    })
    env.pop("PYTEST_ADDOPTS", None)
    env.pop("PYTEST_PLUGINS", None)
    completed = subprocess.run(
        [sys.executable, "-B", "-m", "pytest", "--collect-only", "-q",
         "-p", "no:cacheprovider", "-p", "tests.pdo_gate_collection_plugin", *extra_args],
        cwd=REPO / "services" / "api", env=env, capture_output=True, text=True, timeout=180,
    )
    assert completed.returncode == 0, completed.stdout[-2000:] + completed.stderr[-2000:]
    return json.loads(output_path.read_text(encoding="utf-8"))


def _write_full_artifacts_from_collection(root: Path, collection: dict) -> dict:
    root.mkdir(parents=True, exist_ok=True)
    collection_path = root / "collection.json"
    collection_path.write_text(json.dumps(collection), encoding="utf-8")
    fixture = json.loads(FULL_EXPECTED_FIXTURE.read_text(encoding="utf-8"))
    expected = {(item["classname"], item["name"]): item for item in fixture["expected_failures"]}
    junit = root / "pytest-results.xml"
    suites = ET.Element("testsuites")
    suite = ET.SubElement(suites, "testsuite", tests=str(len(collection["nodes"])),
                          failures=str(len(expected)), errors="0", skipped="0")
    for node in collection["nodes"]:
        key = (node["classname"], node["name"])
        case = ET.SubElement(suite, "testcase", classname=key[0], name=key[1])
        if key in expected:
            item = expected[key]
            message = item["exception"] + "\n" + "\n".join(item["message_substrings"])
            failure = ET.SubElement(case, "failure", message=message, type=item["exception"])
            failure.text = message
    ET.ElementTree(suites).write(junit, encoding="utf-8", xml_declaration=True)
    manifest = {
        "api_evidence_manifest_sha256": "a" * 64,
        "full_candidate_manifest_sha256": "b" * 64,
        "generated_test_inputs_sha256": "c" * 64,
        "generated_test_inputs": {"schema": "pdo.generated-test-inputs.v1", "entries": [
            {"path": lane.GENERATED_TEST_INPUTS[0], "present": True, "size": 5, "sha256": "e" * 64}
        ]},
    }
    start = root / "candidate-start.json"
    end = root / "candidate-end.json"
    start.write_text(json.dumps(manifest, sort_keys=True), encoding="utf-8")
    end.write_bytes(start.read_bytes())
    receipt = root / "receipt.json"
    receipt.write_text(json.dumps({
        "schema_version": "pdo.test-run-receipt.v1",
        "run_id": "full-gate-synthetic",
        "lane": "windows-dev-pooler",
        "selection": "full",
        "started_at": "2026-12-15T06:00:00Z",
        "updated_at": "2026-12-15T06:00:00Z",
        "databases": {
            "pdo_test_full_gate_synthetic": {
                "name": "pdo_test_full_gate_synthetic",
                "purpose": "full-gate-synthetic",
                "state": "dropped_verified_absent",
                "tag": "pdo-test-run:full-gate-synthetic",
            }
        },
    }, sort_keys=True), encoding="utf-8")
    result = {
        "run_id": "full-gate-synthetic", "lane": "windows-dev-pooler", "phase": "complete",
        "selection": "full", "pytest_started": True, "pytest_finished": True,
        "collection_complete": True, "receipt_finalized": True, "db_receipt_finalized": True,
        "pytest_exit_code": 1, "collected_test_count": len(collection["nodes"]),
        "executed_test_count": len(collection["nodes"]), "expected_test_count": len(collection["nodes"]),
        "observed_failures": len(expected), "observed_errors": 0,
        "junit_sha256": hashlib.sha256(junit.read_bytes()).hexdigest(),
        "junit_size": junit.stat().st_size,
        "api_evidence_manifest_sha256": "a" * 64,
        "full_candidate_manifest_sha256": "b" * 64,
        "generated_test_inputs_sha256": "c" * 64,
        "start_manifest_sha256": hashlib.sha256(start.read_bytes()).hexdigest(),
        "end_manifest_sha256": hashlib.sha256(end.read_bytes()).hexdigest(),
        "db_receipt_sha256": hashlib.sha256(receipt.read_bytes()).hexdigest(),
        "db_receipt_run_id": "full-gate-synthetic", "db_receipt_lane": "windows-dev-pooler",
        "db_receipt_selection": "full", "db_receipt_schema_version": "pdo.test-run-receipt.v1",
        "ready_for_classification": True,
    }
    result_path = root / "result.json"
    result_path.write_text(json.dumps(result), encoding="utf-8")
    return {"result": result_path, "junit": junit, "collection": collection_path,
            "start": start, "end": end, "receipt": receipt}


def _classify_full_artifacts(artifacts: dict) -> dict:
    return classifier.classify(
        result_path=artifacts["result"], junit_path=artifacts["junit"],
        collection_path=artifacts["collection"], start_manifest_path=artifacts["start"],
        end_manifest_path=artifacts["end"], expected_path=FULL_EXPECTED_FIXTURE,
        mode="full", db_receipt_path=artifacts["receipt"],
    )


def test_real_default_and_explicit_full_collection_args_source_gate(tmp_path):
    default_path = tmp_path / "default-collection.json"
    default = _run_repo_collection(default_path)
    assert default["selection"] == "full"
    assert default["collection_finalized"] is True
    assert default["args_source_name"] == "TESTPATHS"
    assert default["args_source_value"] == 3
    assert default["positional_test_targets"] == ["tests"]
    assert default["keyword_expression"] == "" and default["mark_expression"] == ""
    assert default["deselected_count"] == 0 and default["deselected_nodeids"] == []
    assert default["collected_before_selection_count"] == default["node_count"] == len(default["nodes"])
    assert default["node_count"] >= 2000
    nodeids = {node["nodeid"] for node in default["nodes"]}
    fixture = json.loads(FULL_EXPECTED_FIXTURE.read_text(encoding="utf-8"))
    assert all(item["nodeid"] in nodeids for item in fixture["expected_failures"])
    assert all(item["nodeid"] in nodeids for item in fixture["shared_passing"])

    artifacts = _write_full_artifacts_from_collection(tmp_path / "artifacts", default)
    verdict = _classify_full_artifacts(artifacts)
    assert verdict["verdict"] == "GO", verdict["reasons"]
    assert verdict["expected_failures"] == 11 and verdict["shared_passing"] == 5

    explicit_path = tmp_path / "explicit-collection.json"
    explicit = _run_repo_collection(explicit_path, ("tests",))
    assert explicit["args_source_name"] == "ARGS"
    assert explicit["args_source_value"] == 1
    assert explicit["positional_test_targets"] == ["tests"]
    assert explicit["deselected_count"] == 0
    assert explicit["nodes_sha256"] == default["nodes_sha256"]
    artifacts["collection"].write_text(json.dumps(explicit), encoding="utf-8")
    explicit_verdict = _classify_full_artifacts(artifacts)
    assert explicit_verdict["verdict"] == "NO-GO"
    assert any(reason.startswith("full_mode_explicit_argv_selection") for reason in explicit_verdict["reasons"])

    base = json.loads(default_path.read_text(encoding="utf-8"))
    def classify_variant(mutator):
        variant = json.loads(json.dumps(base))
        mutator(variant)
        artifacts["collection"].write_text(json.dumps(variant), encoding="utf-8")
        return _classify_full_artifacts(artifacts)

    v = classify_variant(lambda c: (c.pop("args_source_name"), c.pop("args_source_value")))
    assert v["verdict"] == "NO-GO" and "full_mode_missing_args_source_proof" in v["reasons"]
    v = classify_variant(lambda c: c.update({"args_source_value": 1}))
    assert v["verdict"] == "NO-GO" and "full_mode_ambiguous_args_source_proof" in v["reasons"]
    v = classify_variant(lambda c: c.update({"args_source_name": "BOGUS", "args_source_value": 3}))
    assert v["verdict"] == "NO-GO" and "full_mode_ambiguous_args_source_proof" in v["reasons"]
    v = classify_variant(lambda c: c.update({"positional_test_targets": ["other_suite"]}))
    assert v["verdict"] == "NO-GO" and any(r.startswith("full_mode_unexpected_default_root") for r in v["reasons"])
    v = classify_variant(lambda c: c.update({"args_source_name": "INVOCATION_DIR", "args_source_value": 2}))
    assert v["verdict"] == "NO-GO" and any("full_mode_unexpected_args_source:INVOCATION_DIR" == r for r in v["reasons"])
    v = classify_variant(lambda c: c.update({"keyword_expression": "repository_inspector"}))
    assert v["verdict"] == "NO-GO" and any(r.startswith("full_mode_unexpected_keyword_selection") for r in v["reasons"])
    v = classify_variant(lambda c: c.update({"mark_expression": "slow"}))
    assert v["verdict"] == "NO-GO" and any(r.startswith("full_mode_unexpected_mark_selection") for r in v["reasons"])
    def add_deselection(c):
        c["deselected_nodeids"] = [base["nodes"][0]["nodeid"]]
        c["deselected_count"] = 1
        c["deselected_sha256"] = hashlib.sha256(
            json.dumps(c["deselected_nodeids"], sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
    v = classify_variant(add_deselection)
    assert v["verdict"] == "NO-GO" and "full_mode_unexpected_deselection" in v["reasons"]
    artifacts["collection"].write_text(json.dumps(default), encoding="utf-8")
    original_result = artifacts["result"].read_text(encoding="utf-8")
    incomplete = json.loads(original_result)
    incomplete["phase"] = "incomplete"
    incomplete["ready_for_classification"] = False
    artifacts["result"].write_text(json.dumps(incomplete), encoding="utf-8")
    v = _classify_full_artifacts(artifacts)
    assert v["verdict"] == "NO-GO" and any("result_phase_not_complete" in r for r in v["reasons"])
    artifacts["result"].write_text(original_result, encoding="utf-8")


def test_classifier_rejects_changed_generated_provider_artifact(tmp_path):
    result_path, junit, manifest, start, end, receipt = _write_synthetic_artifacts(tmp_path / "ok", generated_present=True)
    ok = classifier.classify(
        result_path=result_path, junit_path=junit, collection_path=tmp_path / "ok" / "collection.json",
        start_manifest_path=start, end_manifest_path=end, expected_path=None,
        mode="focused", expected_selection="profile:windows-dev-db-gate", db_receipt_path=receipt,
    )
    assert ok["verdict"] == "GO", ok["reasons"]

    bad_root = tmp_path / "changed"
    result_path, junit, manifest, start, end, receipt = _write_synthetic_artifacts(bad_root, generated_present=True)
    result = json.loads(result_path.read_text())
    changed = json.loads(json.dumps(manifest))
    changed["generated_test_inputs"]["entries"][0]["sha256"] = "f" * 64
    changed["generated_test_inputs_sha256"] = "f" * 64
    ## change only end manifest -> drift must be detected before classification
    end.write_text(json.dumps(changed, sort_keys=True), encoding="utf-8")
    result["end_manifest_sha256"] = lane.hashlib.sha256(end.read_bytes()).hexdigest()
    result_path.write_text(json.dumps(result), encoding="utf-8")
    bad = classifier.classify(
        result_path=result_path, junit_path=junit, collection_path=bad_root / "collection.json",
        start_manifest_path=start, end_manifest_path=end, expected_path=None,
        mode="focused", expected_selection="profile:windows-dev-db-gate", db_receipt_path=receipt,
    )
    assert bad["verdict"] == "NO-GO"
    assert any("generated_test_inputs_sha256" in reason or "start_end_manifest" in reason for reason in bad["reasons"])


def test_classifier_requires_bound_terminal_db_receipt_and_focused_negative_controls(tmp_path):
    root = tmp_path / "ok"
    result_path, junit, manifest, start, end, receipt = _write_synthetic_artifacts(root)
    base = dict(
        result_path=result_path, junit_path=junit, collection_path=root / "collection.json",
        start_manifest_path=start, end_manifest_path=end, expected_path=None,
        mode="focused", expected_selection="profile:windows-dev-db-gate",
    )
    assert classifier.classify(**base, db_receipt_path=receipt)["verdict"] == "GO"
    missing = classifier.classify(**base, db_receipt_path=None)
    assert missing["verdict"] == "NO-GO" and "db_receipt_required" in missing["reasons"]

    # Mutating receipt bytes after result finalization must be rejected as stale.
    stale_dir = tmp_path / "stale"
    result_path, junit, manifest, start, end, receipt = _write_synthetic_artifacts(stale_dir)
    stale_receipt = json.loads(receipt.read_text())
    stale_receipt["updated_at"] = "2026-12-15T05:01:00Z"
    receipt.write_text(json.dumps(stale_receipt, sort_keys=True), encoding="utf-8")
    stale = classifier.classify(
        result_path=result_path, junit_path=junit, collection_path=stale_dir / "collection.json",
        start_manifest_path=start, end_manifest_path=end, expected_path=None,
        mode="focused", expected_selection="profile:windows-dev-db-gate", db_receipt_path=receipt,
    )
    assert stale["verdict"] == "NO-GO" and "db_receipt_sha256_mismatch" in stale["reasons"]

    # Empty receipt and focused skip/failure are rejected even without an Inspector manifest.
    empty_dir = tmp_path / "empty"
    result_path, junit, manifest, start, end, receipt = _write_synthetic_artifacts(empty_dir)
    empty_receipt = json.loads(receipt.read_text())
    empty_receipt["databases"] = {}
    receipt.write_text(json.dumps(empty_receipt, sort_keys=True), encoding="utf-8")
    result = json.loads(result_path.read_text())
    result["db_receipt_sha256"] = lane.hashlib.sha256(receipt.read_bytes()).hexdigest()
    result_path.write_text(json.dumps(result), encoding="utf-8")
    empty = classifier.classify(
        result_path=result_path, junit_path=junit, collection_path=empty_dir / "collection.json",
        start_manifest_path=start, end_manifest_path=end, expected_path=None,
        mode="focused", expected_selection="profile:windows-dev-db-gate", db_receipt_path=receipt,
    )
    assert empty["verdict"] == "NO-GO" and "db_receipt_empty_or_unrelated" in empty["reasons"]

    skip_dir = tmp_path / "skip"
    result_path, junit, manifest, start, end, receipt = _write_synthetic_artifacts(skip_dir)
    suite = ET.parse(junit).getroot()
    case = next(suite.iter("testcase"))
    ET.SubElement(case, "skipped", message="skipped")
    suite.set("skipped", "1")
    ET.ElementTree(suite).write(junit, encoding="utf-8", xml_declaration=True)
    result = json.loads(result_path.read_text())
    result["junit_sha256"] = lane.hashlib.sha256(junit.read_bytes()).hexdigest()
    result["junit_size"] = junit.stat().st_size
    result["observed_failures"] = 0
    result_path.write_text(json.dumps(result), encoding="utf-8")
    skipped = classifier.classify(
        result_path=result_path, junit_path=junit, collection_path=skip_dir / "collection.json",
        start_manifest_path=start, end_manifest_path=end, expected_path=None,
        mode="focused", expected_selection="profile:windows-dev-db-gate", db_receipt_path=receipt,
    )
    assert skipped["verdict"] == "NO-GO" and any(r.startswith("unexpected_skip") for r in skipped["reasons"])


def test_real_pytest_narrowed_full_collection_cannot_become_go(tmp_path):
    tests_dir = tmp_path / "tests"
    tests_dir.mkdir()
    (tests_dir / "test_gate_collection_a.py").write_text(
        "def test_keep_me():\n    assert True\n\ndef test_drop_me():\n    assert True\n", encoding="utf-8")
    junit = tmp_path / "pytest-results.xml"
    collection_path = tmp_path / "collection.json"
    env = dict(os.environ, PYTHONPATH=str(REPO / "services" / "api"),
               PDO_GATE_COLLECTION_PATH=str(collection_path), PDO_GATE_SELECTION="full")
    completed = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-p", "tests.pdo_gate_collection_plugin",
         "--junitxml", str(junit), str(tests_dir), "-k", "keep_me"],
        cwd=REPO / "services" / "api", env=env, capture_output=True, text=True, timeout=120,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
    collection = json.loads(collection_path.read_text())
    assert collection["collection_finalized"] is True
    assert collection["node_count"] == 1
    assert collection["collected_before_selection_count"] == 2
    assert len(collection["deselected_nodeids"]) == 1
    assert collection["keyword_expression"] == "keep_me"
    # Feed the real collection/JUnit into the classifier as a claimed full run: still NO-GO.
    manifest = {
        "api_evidence_manifest_sha256": "a" * 64,
        "full_candidate_manifest_sha256": "b" * 64,
        "generated_test_inputs_sha256": "c" * 64,
        "generated_test_inputs": {"schema": "pdo.generated-test-inputs.v1", "entries": [
            {"path": lane.GENERATED_TEST_INPUTS[0], "present": True, "size": 1, "sha256": "e" * 64}
        ]},
    }
    start = tmp_path / "start.json"
    end = tmp_path / "end.json"
    start.write_text(json.dumps(manifest, sort_keys=True)); end.write_bytes(start.read_bytes())
    receipt = tmp_path / "receipt.json"
    receipt.write_text(json.dumps({
        "schema_version": "pdo.test-run-receipt.v1", "run_id": "narrow", "lane": "windows-dev-pooler",
        "selection": "full", "databases": {"pdo_test_narrow_1234": {"name": "pdo_test_narrow_1234",
        "tag": "pdo-test-run:narrow", "state": "dropped_verified_absent"}},
    }, sort_keys=True))
    result = {
        "run_id": "narrow", "lane": "windows-dev-pooler", "phase": "complete", "selection": "full",
        "pytest_started": True, "pytest_finished": True, "collection_complete": True,
        "receipt_finalized": True, "db_receipt_finalized": True, "pytest_exit_code": 0,
        "collected_test_count": collection["node_count"], "executed_test_count": collection["node_count"],
        "expected_test_count": collection["node_count"], "observed_failures": 0, "observed_errors": 0,
        "junit_sha256": lane.hashlib.sha256(junit.read_bytes()).hexdigest(), "junit_size": junit.stat().st_size,
        "api_evidence_manifest_sha256": "a" * 64, "full_candidate_manifest_sha256": "b" * 64,
        "generated_test_inputs_sha256": "c" * 64,
        "start_manifest_sha256": lane.hashlib.sha256(start.read_bytes()).hexdigest(),
        "end_manifest_sha256": lane.hashlib.sha256(start.read_bytes()).hexdigest(),
        "db_receipt_sha256": lane.hashlib.sha256(receipt.read_bytes()).hexdigest(),
        "db_receipt_run_id": "narrow", "db_receipt_lane": "windows-dev-pooler",
        "db_receipt_selection": "full", "db_receipt_schema_version": "pdo.test-run-receipt.v1",
        "ready_for_classification": True,
    }
    result_path = tmp_path / "result.json"
    result_path.write_text(json.dumps(result))
    expected = REPO / "services" / "api" / "tests" / "fixtures" / "windows-api-gate-expected-failures.v1.json"
    verdict = classifier.classify(
        result_path=result_path, junit_path=junit, collection_path=collection_path,
        start_manifest_path=start, end_manifest_path=end, expected_path=expected,
        mode="full", db_receipt_path=receipt,
    )
    assert verdict["verdict"] == "NO-GO"
    assert any("unexpected_deselection" in reason for reason in verdict["reasons"])
    assert any("full_mode_unexpected_keyword_selection" in reason for reason in verdict["reasons"])


def test_manifest_hashes_generated_provider_bundle_separately_from_source(tmp_path):
    repo = tmp_path / "repo"
    (repo / "services" / "api").mkdir(parents=True)
    (repo / "apps" / "web").mkdir(parents=True)
    (repo / "packages" / "provider-runtime" / ".test-dist").mkdir(parents=True)
    (repo / ".gitignore").write_text("packages/provider-runtime/.test-dist/\n", encoding="utf-8")
    (repo / "package.json").write_text("{}\n", encoding="utf-8")
    api_file = repo / "services" / "api" / "app.py"
    api_file.write_text("print('ok')\n", encoding="utf-8")
    web_file = repo / "apps" / "web" / "main.ts"
    web_file.write_text("export const x = 1\n", encoding="utf-8")
    bundle = repo / "packages" / "provider-runtime" / ".test-dist" / "pdo-provider-runtime.mjs"
    bundle.write_text("original-bundle\n", encoding="utf-8")
    subprocess.run([lane._git_executable(), "-C", str(repo), "init", "-q"], check=True)
    subprocess.run([lane._git_executable(), "-C", str(repo), "config", "user.email", "test@example.invalid"], check=True)
    subprocess.run([lane._git_executable(), "-C", str(repo), "config", "user.name", "Test"], check=True)
    subprocess.run([lane._git_executable(), "-C", str(repo), "add", ".gitignore", "package.json",
                    "services/api/app.py", "apps/web/main.ts"], check=True)
    subprocess.run([lane._git_executable(), "-C", str(repo), "commit", "-q", "-m", "seed"], check=True)
    first = lane.compute_lane_manifests(repo)
    assert first["api_file_count"] > 0
    assert any(entry["path"] == "services/api/app.py" for entry in first["api_files"])
    assert all(not entry["path"].startswith("C:/") and ":" not in entry["path"] for entry in first["files"])
    bundle.write_text("changed-bundle\n", encoding="utf-8")
    second = lane.compute_lane_manifests(repo)
    assert first["full_candidate_manifest_sha256"] == second["full_candidate_manifest_sha256"]
    assert first["api_evidence_manifest_sha256"] == second["api_evidence_manifest_sha256"]
    assert first["generated_test_inputs_sha256"] != second["generated_test_inputs_sha256"]
    api_file.write_text("print('changed')\n", encoding="utf-8")
    third = lane.compute_lane_manifests(repo)
    assert third["api_evidence_manifest_sha256"] != second["api_evidence_manifest_sha256"]
    assert third["full_candidate_manifest_sha256"] != second["full_candidate_manifest_sha256"]
    web_file.write_text("export const x = 2\n", encoding="utf-8")
    fourth = lane.compute_lane_manifests(repo)
    assert fourth["api_evidence_manifest_sha256"] == third["api_evidence_manifest_sha256"]
    assert fourth["full_candidate_manifest_sha256"] != third["full_candidate_manifest_sha256"]


def test_windows_lane_guard_rejects_pooler_without_explicit_lane_and_bad_shapes(monkeypatch, tmp_path):
    run_dir, _run_id = _new_run(tmp_path)
    ca = run_dir / lane.CA_NAME
    ca.write_text("fake\n", encoding="ascii")
    monkeypatch.setenv("PDO_TEST_RUN_DIR", str(run_dir))
    monkeypatch.setenv("PDO_TEST_DATABASE_LANE", "windows-dev-pooler")
    monkeypatch.setattr(lane, "validate_ca_file", lambda path: Path(path))
    direct = "postgresql://pdo_test_admin:pw@db.sziabjtbrpduyuydcfog.supabase.co:5432/postgres?sslmode=require&channel_binding=require"
    derived = lane.derive_pooler_admin_url(direct, ca)
    assert derived.startswith("postgresql://pdo_test_admin.sziabjtbrpduyuydcfog:")
    assert "sslmode=verify-full" in derived
    assert "%" not in derived
    assert f"sslrootcert={ca}" in derived
    target = derived.replace("/postgres?", "/pdo_test_lane_case_1234?")
    assert lane.validate_windows_dev_pooler_test_url(target) == target
    bad = target.replace("channel_binding=prefer", "channel_binding=require")
    with pytest.raises(lane.ReceiptError):
        lane.validate_windows_dev_pooler_test_url(bad)
    with pytest.raises(lane.ReceiptError):
        lane.derive_pooler_admin_url(direct.replace("sziabjtbrpduyuydcfog", "aaaaaaaaaaaaaaaaaaaa"), ca)
    # Existing direct lane guard still rejects a pooler URL when no lane is selected.
    with pytest.raises(RuntimeError, match="direct"):
        postgres_support.validate_disposable_supabase_test_database_url(target)
    # Existing loopback lane remains unchanged.
    loop = "postgresql://postgres:postgres@127.0.0.1:5432/pdo_test"
    assert "127.0.0.1:5432/pdo_test" in postgres_support._validate_ci_container_test_database_url(loop)
