from __future__ import annotations

import argparse
import hashlib
import os
import tempfile
from pathlib import Path

import grpc_tools
from grpc_tools import protoc


REPOSITORY_ROOT = Path(__file__).resolve().parents[3]
PROTO_ROOT = REPOSITORY_ROOT / "packages" / "local-runtime-protocol" / "proto"
PROTO_FILES = (
    "pdo/local_runtime/v1/common.proto",
    "pdo/local_runtime/v1/enrollment.proto",
    "pdo/local_runtime/v1/control.proto",
)
CONSUMER_ROOTS = (
    REPOSITORY_ROOT / "services" / "api",
    REPOSITORY_ROOT / "services" / "local-runtime" / "src",
)
PACKAGE_MARKERS = {
    "pdo/__init__.py": b'"""Generated PDO protocol namespace."""\n',
    "pdo/local_runtime/__init__.py": b'"""Generated local-runtime protocol namespace."""\n',
    "pdo/local_runtime/v1/__init__.py": b'"""PDO local-runtime protocol version 1."""\n',
}


def _generated_bytes() -> dict[str, bytes]:
    with tempfile.TemporaryDirectory(prefix="pdo-local-runtime-protocol-") as temporary:
        output_root = Path(temporary)
        bundled_proto = Path(grpc_tools.__file__).resolve().parent / "_proto"
        arguments = [
            "grpc_tools.protoc",
            f"--proto_path={PROTO_ROOT}",
            f"--proto_path={bundled_proto}",
            f"--python_out={output_root}",
            f"--grpc_python_out={output_root}",
            *PROTO_FILES,
        ]
        result = protoc.main(arguments)
        if result != 0:
            raise SystemExit(result)

        expected = dict(PACKAGE_MARKERS)
        generated_directory = output_root / "pdo" / "local_runtime" / "v1"
        for path in sorted(generated_directory.glob("*_pb2*.py")):
            relative = path.relative_to(output_root).as_posix()
            expected[relative] = path.read_bytes()
        return expected


def _managed_paths(consumer_root: Path) -> set[str]:
    managed = set(PACKAGE_MARKERS)
    generated_directory = consumer_root / "pdo" / "local_runtime" / "v1"
    if generated_directory.exists():
        managed.update(
            path.relative_to(consumer_root).as_posix()
            for path in generated_directory.glob("*_pb2*.py")
        )
    return managed


def _digest(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def _atomic_write(path: Path, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
        temporary = Path(handle.name)
        handle.write(payload)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, path)


def _write(expected: dict[str, bytes]) -> int:
    for consumer_root in CONSUMER_ROOTS:
        extras = _managed_paths(consumer_root) - set(expected)
        for relative in sorted(extras):
            (consumer_root / relative).unlink()
        for relative, payload in sorted(expected.items()):
            _atomic_write(consumer_root / relative, payload)
            print(f"WRITE {relative} {_digest(payload)}")
    return 0


def _check(expected: dict[str, bytes]) -> int:
    drift: list[str] = []
    for consumer_root in CONSUMER_ROOTS:
        label = consumer_root.relative_to(REPOSITORY_ROOT).as_posix()
        actual_paths = _managed_paths(consumer_root)
        for relative in sorted(set(expected) - actual_paths):
            drift.append(f"MISSING {label}/{relative}")
        for relative in sorted(actual_paths - set(expected)):
            drift.append(f"EXTRA {label}/{relative}")
        for relative, payload in sorted(expected.items()):
            target = consumer_root / relative
            if target.exists() and target.read_bytes() != payload:
                drift.append(f"CHANGED {label}/{relative}")
            elif target.exists():
                print(f"OK {label}/{relative} {_digest(payload)}")
    if drift:
        for item in drift:
            print(item)
        return 1
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate the PDO local-runtime protobuf clients.")
    parser.add_argument("--check", action="store_true", help="Report drift without writing files.")
    args = parser.parse_args()
    expected = _generated_bytes()
    return _check(expected) if args.check else _write(expected)


if __name__ == "__main__":
    raise SystemExit(main())
