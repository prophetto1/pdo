from app.runtime.process_binding import parse_positive_pid, resolve_vscode_pid


def test_parse_positive_pid():
    assert parse_positive_pid(None) is None
    assert parse_positive_pid("0") is None
    assert parse_positive_pid("-1") is None
    assert parse_positive_pid("42") == 42
    assert parse_positive_pid(99) == 99


def test_resolve_vscode_pid_prefers_env():
    pid = resolve_vscode_pid(
        environ={"VSCODE_PID": "32001"},
        current_pid=41001,
        process_snapshot=[],
    )
    assert pid == 32001


def test_resolve_vscode_pid_walks_parent_chain():
    snapshot = [
        {"process_id": 41001, "parent_process_id": 40001, "name": "grok.exe"},
        {"process_id": 40001, "parent_process_id": 32001, "name": "powershell.exe"},
        {"process_id": 32001, "parent_process_id": 1, "name": "Code.exe"},
    ]
    pid = resolve_vscode_pid(
        environ={},
        current_pid=41001,
        process_snapshot=snapshot,
    )
    assert pid == 32001


def test_resolve_vscode_pid_missing():
    assert (
        resolve_vscode_pid(
            environ={},
            current_pid=1,
            process_snapshot=[{"process_id": 1, "parent_process_id": 0, "name": "python.exe"}],
        )
        is None
    )
