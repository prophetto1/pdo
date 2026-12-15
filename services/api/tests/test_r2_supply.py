"""Offline checks for the production Files renewal, including retries and credential boundaries."""

import importlib.util
import io
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

script = Path(__file__).resolve().parents[3] / "scripts/deploy/renew-r2-credentials.py"
spec = importlib.util.spec_from_file_location("pdo_r2_supply", script)
supply = importlib.util.module_from_spec(spec)
spec.loader.exec_module(supply)

ACCOUNT = "a" * 32
GRANT = {"accessKeyId": "test-access", "secretAccessKey": "test-secret", "sessionToken": "test+session/1="}
NOW = 1_800_000_000
DAY = 86_400
DIGEST = "sha256:" + "7" * 64


def stamp(epoch):
    return datetime.fromtimestamp(epoch, timezone.utc).isoformat()


@pytest.fixture
def provider(monkeypatch):
    for name, value in {"GITHUB_REF": "refs/heads/main", "FLY_API_TOKEN": "test-fly",
                        "CLOUDFLARE_ACCOUNT_ID": ACCOUNT, "CLOUDFLARE_API_TOKEN": "test-cloud",
                        "PDO_R2_PARENT_ACCESS_KEY_ID": "test-parent"}.items():
        monkeypatch.setenv(name, value)
    machine = {"state": "stopped", "image_ref": {"digest": DIGEST}, "config": {"env": {
        "PDO_R2_BUCKET": "kai-chattr-prod", "PDO_OBJECT_STORAGE_KEY_PREFIX": "pdo/prod",
    }}}
    statuses = {name: "Deployed" for name in supply.SUPPLIED | {"PDO_SESSION_TOKEN", "PDO_DATABASE_URL"}}
    timestamps = {name: stamp(NOW - DAY) for name in statuses}
    run = Mock(return_value="vol_fixture")
    mint_and_stage = Mock()
    activated = Mock()
    health = Mock()
    monkeypatch.setattr(supply, "run_command", run)
    monkeypatch.setattr(supply, "collect_status", lambda: (statuses, timestamps))
    monkeypatch.setattr(supply, "secret_statuses", lambda: statuses)
    monkeypatch.setattr(supply, "fly_json", lambda *args: [machine] if args == ("machines", "list") else [])
    monkeypatch.setattr(supply, "stage", mint_and_stage)
    monkeypatch.setattr(supply, "ensure_activated", activated)
    monkeypatch.setattr(supply, "ensure_healthy", health)
    monkeypatch.setattr(supply.time, "time", lambda: NOW)
    return SimpleNamespace(machine=machine, status=statuses, times=timestamps, run=run,
                           stage=mint_and_stage, activated=activated, health=health)


def test_mint_uses_only_the_one_scoped_seven_day_grant(monkeypatch):
    request = Mock(return_value={"success": True, "result": GRANT})
    monkeypatch.setattr(supply, "request_json", request)
    assert supply.mint(ACCOUNT, "parent-id", "bearer") == GRANT
    request.assert_called_once_with(f"https://api.cloudflare.com/client/v4/accounts/{ACCOUNT}/r2/temp-access-credentials",
                                    "bearer", {"bucket": "kai-chattr-prod", "parentAccessKeyId": "parent-id",
                                               "permission": "object-read-write", "prefixes": ["pdo/prod/"],
                                               "ttlSeconds": 604800})
    for account, parent in [("foreign.invalid", "parent"), (ACCOUNT, "invalid\nname")]:
        with pytest.raises(supply.SupplyError):
            supply.mint(account, parent, "bearer")
    assert request.call_count == 1
    for response in [{"success": False, "result": GRANT}, {"success": True, "result": {}},
                     {"success": True, "result": {**GRANT, "sessionToken": "first\nOTHER=second"}}]:
        request.return_value = response
        with pytest.raises(supply.SupplyError):
            supply.mint(ACCOUNT, "parent", "bearer")


def test_atomically_stage_using_stdin_after_a_real_client_roundtrip(monkeypatch, capsys):
    for key, value in {"CLOUDFLARE_ACCOUNT_ID": ACCOUNT, "CLOUDFLARE_API_TOKEN": "fake-cloud",
                       "PDO_R2_PARENT_ACCESS_KEY_ID": "fake-parent"}.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(supply, "mint", lambda *args: GRANT)
    monkeypatch.setattr(supply.time, "time", lambda: NOW)
    sent = []
    objects = {}
    s3 = Mock()
    s3.put_object.side_effect = lambda Bucket, Key, Body, ContentType: objects.update({(Bucket, Key): Body})
    s3.get_object.side_effect = lambda Bucket, Key: {"Body": io.BytesIO(objects[Bucket, Key])}
    s3.delete_object.side_effect = lambda Bucket, Key: objects.pop((Bucket, Key))

    def head(Bucket, Key):
        if (Bucket, Key) in objects:
            return {"ContentLength": len(objects[Bucket, Key])}
        from botocore.exceptions import ClientError
        raise ClientError({"Error": {"Code": "404"}}, "HeadObject")

    s3.head_object.side_effect = head
    monkeypatch.setattr(supply.R2ObjectStorage, "_client_or_create", lambda self: s3)
    monkeypatch.setattr(supply, "run_command", lambda args, stdin: sent.append((args, stdin)))
    supply.stage()
    assert [call[0] for call in s3.mock_calls] == ["put_object", "head_object", "get_object", "delete_object", "head_object"]
    assert all(call.kwargs["Key"].startswith("pdo/prod/.pdo-release-checks/") for call in s3.mock_calls)
    assert all(call.kwargs["Bucket"] == "kai-chattr-prod" for call in s3.mock_calls)
    assert len({call.kwargs["Key"] for call in s3.mock_calls}) == 1
    assert objects == {}
    [(args, stdin)] = sent
    assert args == ["flyctl", "secrets", "import", "--stage", "--app", "pdo-leg10bench-api"]
    values = dict(line.split("=", 1) for line in stdin.splitlines())
    assert set(values) == supply.SUPPLIED
    assert values[supply.TOKEN] == GRANT["sessionToken"]
    assert values[supply.LEASE] == str(NOW + 604800)
    assert not {"PDO_SESSION_TOKEN", "PDO_R2_BUCKET", "PDO_OBJECT_STORAGE_KEY_PREFIX"}.intersection(values)
    assert capsys.readouterr() == ("", "")
    sent.clear()
    s3.get_object.side_effect = lambda **kwargs: {"Body": io.BytesIO(b"wrong bytes")}
    with pytest.raises(supply.SupplyError, match="write/read"):
        supply.stage()
    assert not sent and not objects


@pytest.mark.parametrize("mode", ["stage", "renew"])
def test_fresh_grant_survives_release_and_schedule_without_reissuing_or_restarting(provider, mode):
    supply.supply(mode)
    provider.stage.assert_not_called()
    assert [call.args[0][-1] for call in provider.run.call_args_list] == ["before"]


def test_scheduled_rotation_touches_only_the_existing_image_and_volume(provider):
    provider.times.update({key: stamp(NOW - 4 * DAY) for key in supply.SUPPLIED})
    supply.supply("renew")
    provider.stage.assert_called_once()
    before, deploy, after = [call.args[0] for call in provider.run.call_args_list]
    assert before[-1] == "before"
    assert deploy == ["flyctl", "secrets", "deploy", "--app", "pdo-leg10bench-api"]
    assert after[-3:] == ["after", "vol_fixture", "registry.fly.io/pdo-leg10bench-api@" + DIGEST]
    provider.activated.assert_called_once()
    provider.health.assert_called_once()


def test_staged_grant_after_interruption_is_activated_without_a_second_mint(provider):
    provider.status[supply.TOKEN] = "Staged"
    supply.supply("renew")
    provider.stage.assert_not_called()
    provider.activated.assert_called_once()


def test_operator_changes_during_the_roundtrip_stay_staged(provider):
    del provider.status[supply.LEASE]
    provider.stage.side_effect = lambda: provider.status.update({"PDO_SESSION_TOKEN": "Staged"})
    with pytest.raises(supply.SupplyError, match="separate"):
        supply.supply("renew")
    assert all(call.args[0][-1] == "before" for call in provider.run.call_args_list)
    provider.activated.assert_not_called()


def test_first_release_stages_without_applying_to_the_old_machine(provider):
    del provider.status[supply.LEASE]
    provider.machine["config"]["env"].clear()
    supply.supply("stage")
    provider.stage.assert_called_once()
    assert len(provider.run.call_args_list) == 1
    provider.activated.assert_not_called()


def test_schedule_refuses_wrong_configuration_and_unrelated_pending_secrets(provider, monkeypatch):
    for key, value in [("PDO_R2_BUCKET", "other"), ("PDO_OBJECT_STORAGE_KEY_PREFIX", "pdo")]:
        with monkeypatch.context() as context:
            context.setitem(provider.machine["config"]["env"], key, value)
            with pytest.raises(supply.SupplyError, match="configuration"):
                supply.supply("renew")
    provider.status["PDO_R2_BUCKET"] = "Staged"
    with pytest.raises(supply.SupplyError, match="overrides"):
        supply.supply("stage")
    del provider.status["PDO_R2_BUCKET"]
    del provider.status[supply.LEASE]
    for status in ["Partial", "Staged", "Unknown", None]:
        provider.status["PDO_SESSION_TOKEN"] = status
        with pytest.raises(supply.SupplyError, match="separate"):
            supply.supply("renew")
    monkeypatch.setenv("GITHUB_REF", "refs/heads/dev")
    with pytest.raises(supply.SupplyError, match="main"):
        supply.supply("stage")
    provider.stage.assert_not_called()
    assert all(call.args[0][-1] == "before" for call in provider.run.call_args_list)


def test_inconsistent_or_missing_provider_timestamps_cannot_extend_the_lease(provider):
    for time in [None, "2026-12-04", "unparseable", stamp(NOW + 10), stamp(NOW - 5 * DAY)]:
        provider.times[supply.TOKEN] = time
        assert not supply.lease_is_fresh(provider.status, provider.times, NOW)


def test_activation_and_health_checks_wait_for_the_supplied_secrets_and_database(monkeypatch):
    deployed = dict.fromkeys(supply.SUPPLIED, "Deployed")
    states = Mock(side_effect=[{**deployed, supply.TOKEN: "Staged"}, deployed])
    health = Mock(side_effect=[supply.SupplyError("retry"), {"ok": True, "database_ready": False},
                               {"ok": True, "service": "pdo-api", "database_ready": True, "database_mode": "postgres"}])
    monkeypatch.setattr(supply, "secret_statuses", states)
    monkeypatch.setattr(supply, "request_json", health)
    monkeypatch.setattr(supply.time, "sleep", lambda _: None)
    supply.ensure_activated()
    supply.ensure_healthy()
    assert states.call_count == 2 and health.call_count == 3


def test_provider_command_errors_and_redirects_do_not_forward_credentials(monkeypatch):
    monkeypatch.setenv("CLOUDFLARE_API_TOKEN", "test-bearer")
    monkeypatch.setenv("PDO_R2_PARENT_ACCESS_KEY_ID", "test-parent")
    run = Mock(return_value=SimpleNamespace(returncode=1, stdout="", stderr="provider-super-secret"))
    monkeypatch.setattr(supply.subprocess, "run", run)
    with pytest.raises(supply.SupplyError) as info:
        supply.run_command(["flyctl", "secrets", "import"], stdin="PDO_R2_SESSION_TOKEN=test-session")
    assert all(value not in str(info.value) for value in ["provider-super-secret", "test-parent", "test-session", "test-bearer"])
    assert set(run.call_args.kwargs["env"]).isdisjoint({"CLOUDFLARE_API_TOKEN", "PDO_R2_PARENT_ACCESS_KEY_ID"})
    assert supply.RefuseRedirects().redirect_request(None, None, 302, "", {}, "https://other.invalid") is None
