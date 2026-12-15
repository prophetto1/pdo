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
from pdo_local_runtime.instance_lock import AlreadyRunningError
from pdo_local_runtime.local_control import (
    LocalControlError,
    notify_binding_added,
    prepare_binding_removal,
)
from pdo_local_runtime.logging_config import configure_safe_logging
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

    commands.add_parser("run", help="run all active local binding streams")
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


async def _run(paths: RuntimePaths) -> int:
    configure_safe_logging()
    daemon = LocalRuntimeDaemon(
        paths=paths,
        credential_store=KeyringBindingCredentialStore(),
    )
    return await daemon.run()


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
        print(json.dumps({"bindings": items}, sort_keys=True, separators=(",", ":")))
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
    if args.command == "run":
        return await _run(paths)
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
