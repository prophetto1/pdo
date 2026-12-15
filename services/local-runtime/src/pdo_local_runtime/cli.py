"""Operator-safe CLI for enrollment and local daemon lifecycle only."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import platform
import sys
from pathlib import Path

from pdo_local_runtime import __version__
from pdo_local_runtime.config import RuntimePaths, default_runtime_home
from pdo_local_runtime.credentials import (
    BindingCredentialError,
    KeyringBindingCredentialStore,
)
from pdo_local_runtime.daemon import LocalRuntimeDaemon
from pdo_local_runtime.enrollment import (
    EnrollmentClient,
    EnrollmentError,
    read_enrollment_secret,
)
from pdo_local_runtime.enrollment_rest import RestEnrollmentClient, RestEnrollmentError
from pdo_local_runtime.host_pipe import HostPipeError
from pdo_local_runtime.instance_lock import AlreadyRunningError
from pdo_local_runtime.local_control import (
    LocalControlError,
    notify_binding_added,
    prepare_binding_removal,
)
from pdo_local_runtime.logging_config import configure_safe_logging
from pdo_local_runtime.rest_state import RestRuntimeState, RestStateError
from pdo_local_runtime.state import RuntimeState, StateError


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="pdo-local-runtime")
    parser.add_argument("--version", action="version", version=__version__)
    commands = parser.add_subparsers(dest="command", required=True)

    enroll = commands.add_parser("enroll", help="enroll one exact project binding")
    enroll.add_argument("--target", required=True, metavar="HOST:PORT")
    enroll.add_argument("--label", help="safe machine label")
    enroll.add_argument("--secret-stdin", action="store_true")
    enroll.add_argument("--allow-insecure-loopback", action="store_true")

    pair = commands.add_parser("pair", help="pair one project via the REST runtime protocol")
    pair.add_argument("--base-url", required=True, help="runtime HTTPS base URL (or loopback http in test)")
    pair.add_argument("--label", help="safe machine label")
    pair.add_argument("--secret-stdin", action="store_true")
    pair.add_argument("--allow-insecure-loopback", action="store_true")

    commands.add_parser("run", help="run all active local binding streams")
    add_target = commands.add_parser("add-target", help="configure one local agent target for a paired REST binding")
    add_target.add_argument("--binding-id", required=True)
    add_target.add_argument("--agent-id", required=True)
    add_target.add_argument("--room-session-id", required=True)
    add_target.add_argument("--harness-profile-id", required=True)
    add_target.add_argument("--harness-kind", required=True, choices=("codex", "hermes"))
    add_target.add_argument("--model-profile-id")
    add_target.add_argument("--harness-command", help="optional explicit harness executable for this target")
    add_target.add_argument("--harness-arg", action="append", default=[])
    add_target.add_argument("--workspace-directory", help="approved existing project folder for cloud_inbox targets")
    remove_target = commands.add_parser("remove-target", help="remove one configured local agent target")
    remove_target.add_argument("--binding-id", required=True)
    remove_target.add_argument("--agent-id", required=True)
    remove_target.add_argument("--room-session-id", required=True)
    mcp = commands.add_parser("mcp-proxy", help="run one per-attempt stdio MCP proxy session")
    mcp.add_argument("--session-file", required=True)
    commands.add_parser("status", help="show local non-secret binding status")

    remove = commands.add_parser(
        "remove-binding",
        help="remove one local binding without claiming server revocation",
    )
    remove.add_argument("binding_public_id")
    remove.add_argument("--yes", action="store_true", help="skip local confirmation")
    return parser


def _runtime_paths() -> RuntimePaths:
    override = os.environ.get("PDO_LOCAL_RUNTIME_HOME")
    home = Path(override) if override else default_runtime_home()
    return RuntimePaths(home)


async def _enroll(args: argparse.Namespace, paths: RuntimePaths) -> int:
    state = RuntimeState(paths.database_path)
    credential_store = KeyringBindingCredentialStore()
    secret = ""
    try:
        secret = read_enrollment_secret(
            secret_stdin=bool(args.secret_stdin),
            stdin=sys.stdin,
        )
        machine_label = args.label or platform.node().strip() or "PDO Windows workstation"
        binding = await EnrollmentClient(
            state=state,
            credential_store=credential_store,
            runtime_version=__version__,
        ).enroll(
            target=args.target,
            enrollment_secret=secret,
            machine_label=machine_label,
            allow_insecure_loopback=bool(args.allow_insecure_loopback),
        )
        await notify_binding_added(paths, binding.binding_public_id)
        print(f"enrolled binding {binding.binding_public_id}")
        return 0
    finally:
        secret = ""
        state.close()


async def _pair(args: argparse.Namespace, paths: RuntimePaths) -> int:
    legacy = RuntimeState(paths.database_path)
    try:
        installation_id = legacy.get_or_create_installation_id()
    finally:
        legacy.close()
    credential_store = KeyringBindingCredentialStore()
    secret = ""
    try:
        secret = read_enrollment_secret(
            secret_stdin=bool(args.secret_stdin),
            stdin=sys.stdin,
        )
        machine_label = args.label or platform.node().strip() or "PDO Windows workstation"
        binding = RestEnrollmentClient(
            state=RestRuntimeState(paths.database_path),
            credential_store=credential_store,
            runtime_version=__version__,
        ).pair(
            base_url=args.base_url,
            enrollment_secret=secret,
            machine_label=machine_label,
            allow_insecure_loopback=bool(args.allow_insecure_loopback),
            installation_id=installation_id,
        )
        await notify_binding_added(paths, binding.binding_public_id)
        print(f"paired binding {binding.binding_public_id}")
        return 0
    finally:
        secret = ""


async def _run(paths: RuntimePaths) -> int:
    configure_safe_logging()
    daemon = LocalRuntimeDaemon(
        paths=paths,
        credential_store=KeyringBindingCredentialStore(),
    )
    return await daemon.run()


def _add_target(args: argparse.Namespace, paths: RuntimePaths) -> int:
    state = RestRuntimeState(paths.database_path)
    binding = state.get_rest_binding(args.binding_id)
    if binding is None or not any(item.binding_public_id == binding.binding_public_id for item in state.list_active_rest_bindings()):
        print("paired REST binding was not found", file=sys.stderr)
        return 1
    state.add_runtime_target(
        binding_public_id=args.binding_id,
        agent_public_id=args.agent_id,
        room_session_id=args.room_session_id,
        harness_profile_id=args.harness_profile_id,
        harness_kind=args.harness_kind,
        model_profile_id=args.model_profile_id,
        harness_command=args.harness_command,
        harness_args=list(args.harness_arg or []),
        workspace_directory=args.workspace_directory,
    )
    print(f"configured runtime target for {args.agent_id}")
    return 0


def _remove_target(args: argparse.Namespace, paths: RuntimePaths) -> int:
    state = RestRuntimeState(paths.database_path)
    state.delete_runtime_target(
        binding_public_id=args.binding_id,
        agent_public_id=args.agent_id,
        room_session_id=args.room_session_id,
    )
    print(f"removed runtime target for {args.agent_id}")
    return 0


def _mcp_proxy(args: argparse.Namespace) -> int:
    from pdo_local_runtime.host_pipe import call_host_pipe
    from pdo_local_runtime.mcp_proxy import McpProxy

    proxy = McpProxy(call_host=lambda name, arguments: call_host_pipe(args.session_file, name, arguments))
    proxy.serve_stdio(sys.stdin, sys.stdout)
    return 0


def _status(paths: RuntimePaths) -> int:
    state = RuntimeState(paths.database_path)
    credential_store = KeyringBindingCredentialStore()
    try:
        items: list[dict[str, object]] = []
        for binding, status in state.list_bindings():
            credential = credential_store.get(binding.binding_public_id)
            credential_present = credential is not None
            credential = None
            items.append(
                {
                    "binding_id": binding.binding_public_id,
                    "organization_id": binding.organization_public_id,
                    "project_id": binding.project_public_id,
                    "grpc_target": binding.grpc_target,
                    "status": status,
                    "credential_present": credential_present,
                }
            )
        rest_state = RestRuntimeState(paths.database_path)
        rest_items = [
            {
                "binding_id": binding.binding_public_id,
                "host_public_id": binding.host_public_id,
                "organization_id": binding.organization_public_id,
                "project_id": binding.project_public_id,
                "runtime_base_url": binding.runtime_base_url,
                "protocol_version": 2,
                "status": "active",
            }
            for binding in rest_state.list_active_rest_bindings()
        ]
        print(json.dumps({"bindings": items, "rest_bindings": rest_items}, sort_keys=True, separators=(",", ":")))
        return 0
    finally:
        state.close()


async def _remove_binding(args: argparse.Namespace, paths: RuntimePaths) -> int:
    state = RuntimeState(paths.database_path)
    credential_store = KeyringBindingCredentialStore()
    binding_id = str(args.binding_public_id)
    try:
        binding = state.get_binding(binding_id)
        if binding is None:
            print("local binding was not found", file=sys.stderr)
            return 1
        status = next(
            current_status
            for current_binding, current_status in state.list_bindings()
            if current_binding.binding_public_id == binding_id
        )
        if status == "active":
            print(
                "revoke this binding through PDO first if it is still active; "
                "this command removes local state only",
                file=sys.stderr,
            )
        if not args.yes:
            answer = input(f"Remove local binding {binding_id}? [y/N] ").strip().casefold()
            if answer not in {"y", "yes"}:
                print("local binding was not removed")
                return 1
        if not await prepare_binding_removal(paths, binding_id):
            print("local binding could not be prepared for removal", file=sys.stderr)
            return 1
        credential_store.delete(binding_id)
        if not state.remove_binding(binding_id):
            print("local binding was not found", file=sys.stderr)
            return 1
        print(f"removed local binding {binding_id}; server revocation was not claimed")
        return 0
    finally:
        state.close()


async def _dispatch(args: argparse.Namespace, paths: RuntimePaths) -> int:
    if args.command == "enroll":
        return await _enroll(args, paths)
    if args.command == "pair":
        return await _pair(args, paths)
    if args.command == "run":
        return await _run(paths)
    if args.command == "add-target":
        return _add_target(args, paths)
    if args.command == "remove-target":
        return _remove_target(args, paths)
    if args.command == "mcp-proxy":
        return _mcp_proxy(args)
    if args.command == "status":
        return _status(paths)
    if args.command == "remove-binding":
        return await _remove_binding(args, paths)
    raise RuntimeError("unsupported local runtime command")


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return asyncio.run(_dispatch(args, _runtime_paths()))
    except (
        AlreadyRunningError,
        BindingCredentialError,
        EnrollmentError,
        RestEnrollmentError,
        RestStateError,
        HostPipeError,
        LocalControlError,
        StateError,
        TypeError,
        ValueError,
    ) as error:
        print(str(error), file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
