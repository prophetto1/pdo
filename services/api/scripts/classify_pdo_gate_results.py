"""Complete-run classifier for the PDO Windows Dev API test lane.

Requires a completed run receipt, matching collection and JUnit evidence, stable
source manifests, and either:
  * full mode: exactly the 11 repository-inspector failures with their expected
    reason signatures plus all five preserved shared passing cases, or
  * focused mode: the explicitly selected profile with no unexpected failure.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import xml.etree.ElementTree as ET
from pathlib import Path


def _sha256(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def classify(
    *,
    result_path: Path,
    junit_path: Path,
    collection_path: Path,
    start_manifest_path: Path,
    end_manifest_path: Path,
    expected_path: Path | None,
    mode: str,
    expected_selection: str = "",
    db_receipt_path: Path | None = None,
) -> dict:
    reasons: list[str] = []
    try:
        result = json.loads(Path(result_path).read_text(encoding="utf-8"))
    except Exception as exc:
        return {"verdict": "NO-GO", "mode": mode, "reasons": [f"missing_or_invalid_result_receipt:{type(exc).__name__}"]}

    if result.get("phase") != "complete":
        reasons.append(f"result_phase_not_complete:{result.get('phase')!r}")
    for key in ("pytest_started", "pytest_finished", "collection_complete", "receipt_finalized", "db_receipt_finalized"):
        if result.get(key) is not True:
            reasons.append(f"result_{key}_not_true:{result.get(key)!r}")
    if mode == "full":
        if result.get("selection") != "full":
            reasons.append(f"full_mode_requires_selection_full:{result.get('selection')!r}")
    elif mode == "focused":
        if not expected_selection:
            reasons.append("focused_mode_requires_expected_selection")
        elif result.get("selection") != expected_selection:
            reasons.append(f"focused_selection_mismatch:{result.get('selection')!r}!={expected_selection!r}")
    else:
        reasons.append("unsupported_classifier_mode")

    # Source manifests: file bytes match receipt values and start == end content.
    try:
        start_raw = Path(start_manifest_path).read_bytes()
        end_raw = Path(end_manifest_path).read_bytes()
        start = json.loads(start_raw)
        end = json.loads(end_raw)
        if _sha256(Path(start_manifest_path)) != result.get("start_manifest_sha256"):
            reasons.append("start_manifest_bytes_do_not_match_result_receipt")
        if _sha256(Path(end_manifest_path)) != result.get("end_manifest_sha256"):
            reasons.append("end_manifest_bytes_do_not_match_result_receipt")
        if start_raw != end_raw:
            reasons.append("start_end_manifest_bytes_differ")
        for key in ("api_evidence_manifest_sha256", "full_candidate_manifest_sha256", "generated_test_inputs_sha256"):
            if not start.get(key):
                reasons.append(f"manifest_missing:{key}")
            if start.get(key) != end.get(key):
                reasons.append(f"manifest_drift:{key}")
            if start.get(key) != result.get(key):
                reasons.append(f"manifest_value_not_matching_result:{key}")
        if mode == "full":
            generated_entries = start.get("generated_test_inputs", {}).get("entries", [])
            if not any(entry.get("present") is True for entry in generated_entries):
                reasons.append("full_mode_generated_provider_bundle_missing")
    except Exception as exc:
        reasons.append(f"invalid_or_missing_manifests:{type(exc).__name__}")

    # Collection receipt.
    collection = None
    try:
        collection = json.loads(Path(collection_path).read_text(encoding="utf-8"))
        nodes = collection.get("nodes", [])
        canonical = json.dumps(nodes, sort_keys=True, separators=(",", ":")).encode("utf-8")
        if hashlib.sha256(canonical).hexdigest() != collection.get("nodes_sha256"):
            reasons.append("collection_nodes_sha256_mismatch")
        if collection.get("node_count") != len(nodes):
            reasons.append("collection_node_count_mismatch")
        if collection.get("selection") != result.get("selection"):
            reasons.append("collection_selection_mismatch")
        if collection.get("node_count") != result.get("collected_test_count"):
            reasons.append("collection_count_not_matching_result_receipt")
        if collection.get("collection_finalized") is not True:
            reasons.append("collection_not_finalized_after_selection")
        deselected = collection.get("deselected_nodeids", [])
        if collection.get("deselected_count") != len(deselected):
            reasons.append("collection_deselected_count_mismatch")
        if hashlib.sha256(json.dumps(deselected, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest() != collection.get("deselected_sha256"):
            reasons.append("collection_deselected_sha256_mismatch")
        if deselected:
            reasons.append(f"unexpected_deselection:{deselected[0]}")
            if mode == "full":
                reasons.append("full_mode_unexpected_deselection")
        collected_before = collection.get("collected_before_selection_count")
        if not isinstance(collected_before, int) or collected_before < len(nodes):
            reasons.append("collection_before_selection_count_invalid")
        elif collected_before != len(nodes) and not deselected:
            reasons.append("collection_narrowed_without_recorded_deselection")
        positional = collection.get("positional_test_targets", [])
        keyword_expression = collection.get("keyword_expression", "")
        mark_expression = collection.get("mark_expression", "")
        if mode == "full":
            args_source_name = collection.get("args_source_name")
            args_source_value = collection.get("args_source_value")
            expected_sources = {"ARGS": 1, "INVOCATION_DIR": 2, "TESTPATHS": 3}
            if "args_source_name" not in collection or "args_source_value" not in collection:
                reasons.append("full_mode_missing_args_source_proof")
            elif (
                not isinstance(args_source_name, str)
                or not isinstance(args_source_value, int)
                or expected_sources.get(args_source_name) != args_source_value
            ):
                reasons.append("full_mode_ambiguous_args_source_proof")
            elif args_source_name == "ARGS":
                reasons.append(f"full_mode_explicit_argv_selection:{positional[:2] if isinstance(positional, list) else positional!r}")
            elif args_source_name != "TESTPATHS":
                reasons.append(f"full_mode_unexpected_args_source:{args_source_name}")
            elif not isinstance(positional, list) or positional != ["tests"]:
                reasons.append(f"full_mode_unexpected_default_root:{positional[:2] if isinstance(positional, list) else positional!r}")
            if not isinstance(positional, list):
                reasons.append("full_mode_invalid_positional_test_targets")
            if keyword_expression:
                reasons.append(f"full_mode_unexpected_keyword_selection:{keyword_expression}")
            if mark_expression:
                reasons.append(f"full_mode_unexpected_mark_selection:{mark_expression}")
        coll_keys = [(node.get("classname", ""), node.get("name", "")) for node in nodes]
        if len(coll_keys) != len(set(coll_keys)):
            reasons.append("collection_duplicate_nodes")
    except Exception as exc:
        reasons.append(f"missing_or_invalid_collection_receipt:{type(exc).__name__}")
        coll_keys = []

    # JUnit evidence.
    cases = []
    try:
        junit_bytes = Path(junit_path).read_bytes()
        if hashlib.sha256(junit_bytes).hexdigest() != result.get("junit_sha256"):
            reasons.append("junit_sha256_mismatch")
        if len(junit_bytes) != result.get("junit_size"):
            reasons.append("junit_size_mismatch")
        root = ET.fromstring(junit_bytes)
        if root.tag not in ("testsuite", "testsuites"):
            reasons.append("invalid_junit_root")
        suites = [root] if root.tag == "testsuite" else list(root.iter("testsuite"))
        cases = [case for suite in suites for case in suite.iter("testcase")]
        declared_tests = sum(int(suite.get("tests", "0")) for suite in suites)
        if len(cases) != declared_tests:
            reasons.append(f"junit_count_mismatch:{len(cases)}!={declared_tests}")
        if declared_tests != result.get("expected_test_count") or declared_tests != result.get("executed_test_count"):
            reasons.append("junit_count_not_matching_result_receipt")
    except Exception as exc:
        reasons.append(f"invalid_junit:{type(exc).__name__}")
        root = None
    if not reasons or collection is not None:
        if len(cases) != result.get("collected_test_count"):
            reasons.append("junit_executed_count_not_matching_collection")

    failures = errors = skipped = 0
    by_key: dict[tuple[str, str], ET.Element] = {}
    for tc in cases:
        key = (tc.get("classname", ""), tc.get("name", ""))
        if key in by_key:
            reasons.append(f"duplicate_testcase:{key[0]}::{key[1]}")
        by_key[key] = tc
        if tc.find("failure") is not None:
            failures += 1
        if tc.find("error") is not None:
            errors += 1
        if tc.find("skipped") is not None:
            skipped += 1
    if failures != result.get("observed_failures", failures):
        reasons.append("failure_count_not_matching_result_receipt")
    if errors != result.get("observed_errors", errors) or errors != 0:
        reasons.append("unexpected_errors_or_error_count_mismatch")
    if coll_keys:
        coll_key_set = set(coll_keys)
        for key in coll_keys:
            if key not in by_key:
                reasons.append(f"collected_test_missing_from_junit:{key[0]}::{key[1]}")
        for key in by_key:
            if key not in coll_key_set:
                reasons.append(f"unexpected_junit_test_not_collected:{key[0]}::{key[1]}")
    exit_code = result.get("pytest_exit_code")
    if exit_code not in (0, 1):
        reasons.append(f"nonzero_non_test_exit:{exit_code}")
    else:
        expected_exit = 1 if failures else 0
        if exit_code != expected_exit:
            reasons.append("exit_code_not_matching_junit_failures")
    if result.get("ready_for_classification") is not True:
        reasons.append("result_not_ready_for_classification")

    # DB receipt finalization: required for both modes, exact bytes bound to result.
    if db_receipt_path is None:
        reasons.append("db_receipt_required")
    else:
        try:
            db_receipt_bytes = Path(db_receipt_path).read_bytes()
            db_receipt_sha = hashlib.sha256(db_receipt_bytes).hexdigest()
            if not result.get("db_receipt_sha256") or db_receipt_sha != result.get("db_receipt_sha256"):
                reasons.append("db_receipt_sha256_mismatch")
            db_receipt = json.loads(db_receipt_bytes)
            allowed_keys = {"schema_version", "run_id", "lane", "selection", "started_at", "updated_at", "databases"}
            if set(db_receipt) - allowed_keys:
                reasons.append("unexpected_db_receipt_keys")
            if db_receipt.get("schema_version") != "pdo.test-run-receipt.v1":
                reasons.append("db_receipt_schema_mismatch")
            if db_receipt.get("run_id") != result.get("run_id") or db_receipt.get("run_id") != result.get("db_receipt_run_id"):
                reasons.append("db_receipt_run_id_mismatch")
            if db_receipt.get("lane") != result.get("lane") or db_receipt.get("lane") != "windows-dev-pooler" or db_receipt.get("lane") != result.get("db_receipt_lane"):
                reasons.append("db_receipt_lane_mismatch")
            if db_receipt.get("selection") != result.get("selection") or db_receipt.get("selection") != result.get("db_receipt_selection"):
                reasons.append("db_receipt_selection_mismatch")
            entries = db_receipt.get("databases")
            if not isinstance(entries, dict) or not entries:
                reasons.append("db_receipt_empty_or_unrelated")
                entries = {}
            pending = {}
            dropped_any = False
            for name, entry in entries.items():
                if not isinstance(entry, dict) or entry.get("name") != name or entry.get("tag") != f"pdo-test-run:{db_receipt.get('run_id')}":
                    reasons.append(f"db_receipt_entry_malformed:{name}")
                    continue
                if entry.get("state") not in {"never_created", "dropped_verified_absent"}:
                    pending[name] = entry.get("state")
                if entry.get("state") == "dropped_verified_absent":
                    dropped_any = True
            if pending:
                reasons.append(f"db_receipt_not_terminal:{pending}")
            if entries and not dropped_any:
                reasons.append("db_receipt_no_dropped_database")
        except Exception as exc:
            reasons.append(f"missing_or_invalid_db_receipt:{type(exc).__name__}")

    expected_fail_keys: set[tuple[str, str]] = set()
    shared_keys: list[tuple[str, str]] = []
    if expected_path is not None:
        try:
            manifest = json.loads(Path(expected_path).read_text(encoding="utf-8"))
        except Exception as exc:
            manifest = {}
            reasons.append(f"missing_or_invalid_expected_failure_manifest:{type(exc).__name__}")
        expected_entries = manifest.get("expected_failures", [])
        for item in expected_entries:
            expected_fail_keys.add((item.get("classname", ""), item.get("name", "")))
        shared_entries = manifest.get("shared_passing", [])
        shared_keys = [(item.get("classname", ""), item.get("name", "")) for item in shared_entries]
        if mode == "full":
            if len(expected_entries) != 11:
                reasons.append(f"expected_failure_manifest_count_not_11:{len(expected_entries)}")
            if len(shared_entries) != 5:
                reasons.append(f"shared_passing_manifest_count_not_5:{len(shared_entries)}")
            for item in expected_entries:
                key = (item.get("classname", ""), item.get("name", ""))
                nid = item.get("nodeid") or f"{key[0]}::{key[1]}"
                tc = by_key.get(key)
                if tc is None:
                    reasons.append(f"missing_expected_inspector_failure:{nid}")
                    continue
                fail = tc.find("failure")
                if fail is None:
                    reasons.append(f"expected_inspector_failure_did_not_fail:{nid}")
                    continue
                message = (fail.get("message") or "") + "\n" + (fail.text or "")
                exception = item.get("exception", "")
                if exception not in message:
                    reasons.append(f"expected_inspector_wrong_exception:{nid}")
                for substring in item.get("message_substrings", []):
                    if substring not in message:
                        reasons.append(f"expected_inspector_wrong_reason:{nid}:missing:{substring[:60]}")
            for key, tc in by_key.items():
                if key in expected_fail_keys:
                    continue
                if tc.find("failure") is not None or tc.find("error") is not None:
                    reasons.append(f"unexpected_failure:{key[0]}::{key[1]}")
            for key in shared_keys:
                tc = by_key.get(key)
                if tc is None:
                    reasons.append(f"missing_shared_case:{key[1]}")
                elif tc.find("failure") is not None or tc.find("error") is not None or tc.find("skipped") is not None:
                    reasons.append(f"shared_case_not_passing:{key[1]}")
        elif mode == "focused":
            pass
    else:
        if mode == "full":
            reasons.append("full_mode_requires_expected_failure_manifest")
    if mode == "focused":
        for key, tc in by_key.items():
            if tc.find("failure") is not None or tc.find("error") is not None:
                reasons.append(f"unexpected_failure:{key[0]}::{key[1]}")
            if tc.find("skipped") is not None:
                reasons.append(f"unexpected_skip:{key[0]}::{key[1]}")

    return {
        "verdict": "NO-GO" if reasons else "GO",
        "mode": mode,
        "selection": result.get("selection"),
        "tests": len(cases),
        "failures": failures,
        "errors": errors,
        "skipped": skipped,
        "expected_failures": len(expected_fail_keys),
        "shared_passing": len(shared_keys),
        "reasons": reasons,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Classify one PDO Windows Dev API gate run.")
    parser.add_argument("--junit", required=True)
    parser.add_argument("--result", required=True)
    parser.add_argument("--collection", required=True)
    parser.add_argument("--start-manifest", required=True)
    parser.add_argument("--end-manifest", required=True)
    parser.add_argument("--expected-failures", default="")
    parser.add_argument("--db-receipt", required=True)
    parser.add_argument("--mode", choices=("full", "focused"), default="full")
    parser.add_argument("--expected-selection", default="profile:windows-dev-db-gate")
    parser.add_argument("--output", default="")
    args = parser.parse_args()
    verdict = classify(
        result_path=Path(args.result),
        junit_path=Path(args.junit),
        collection_path=Path(args.collection),
        start_manifest_path=Path(args.start_manifest),
        end_manifest_path=Path(args.end_manifest),
        expected_path=Path(args.expected_failures) if args.expected_failures else None,
        mode=args.mode,
        expected_selection=args.expected_selection,
        db_receipt_path=Path(args.db_receipt),
    )
    verdict["junit_path"] = str(Path(args.junit))
    verdict["result_receipt_path"] = str(Path(args.result))
    if args.output:
        Path(args.output).write_text(json.dumps(verdict, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps(verdict, sort_keys=True))
    return 0 if verdict["verdict"] == "GO" else 1


if __name__ == "__main__":
    raise SystemExit(main())
