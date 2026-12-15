"""Bounded, secret-safe health probe for the local-runtime gRPC gateway."""

from __future__ import annotations

import argparse
import ipaddress
import re
from collections.abc import Sequence

import grpc
from grpc_health.v1 import health_pb2, health_pb2_grpc


DEADLINE_SECONDS = 3.0
_HOSTNAME = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?$")
_NO_PROXY_OPTIONS = (("grpc.enable_http_proxy", 0),)
_SAFE_RPC_CATEGORIES = frozenset(status.name for status in grpc.StatusCode)


class _SafeArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise ValueError("invalid arguments")


def _parse_target(target: str) -> tuple[str, int]:
    if not target or any(character.isspace() for character in target):
        raise ValueError("invalid target")
    if "://" in target or any(character in target for character in "/?#@"):
        raise ValueError("invalid target")

    if target.startswith("["):
        close = target.find("]")
        if close <= 1 or target[close + 1 : close + 2] != ":":
            raise ValueError("invalid target")
        host = target[1:close]
        port_text = target[close + 2 :]
        ipaddress.IPv6Address(host)
    else:
        host, separator, port_text = target.rpartition(":")
        if not separator or not host or ":" in host:
            raise ValueError("invalid target")
        try:
            ipaddress.ip_address(host)
        except ValueError:
            if not _HOSTNAME.fullmatch(host):
                raise ValueError("invalid target") from None

    if not port_text.isascii() or not port_text.isdecimal():
        raise ValueError("invalid target")
    port = int(port_text)
    if not 1 <= port <= 65535:
        raise ValueError("invalid target")
    return host, port


def _require_numeric_loopback(target: str) -> None:
    host, _port = _parse_target(target)
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        raise ValueError("insecure target must be numeric loopback") from None
    if not address.is_loopback:
        raise ValueError("insecure target must be numeric loopback")


def _parser() -> argparse.ArgumentParser:
    parser = _SafeArgumentParser(description="Check the PDO local-runtime gRPC gateway")
    parser.add_argument("--target", required=True)
    parser.add_argument("--insecure-loopback", action="store_true")
    return parser


def _safe_rpc_category(error: grpc.RpcError) -> str:
    try:
        name = error.code().name
    except Exception:
        return "RPC_ERROR"
    return name if name in _SAFE_RPC_CATEGORIES else "RPC_ERROR"


def main(argv: Sequence[str] | None = None) -> int:
    channel = None
    try:
        arguments = _parser().parse_args(argv)
        _parse_target(arguments.target)
        if arguments.insecure_loopback:
            _require_numeric_loopback(arguments.target)
            channel = grpc.insecure_channel(arguments.target, options=_NO_PROXY_OPTIONS)
        else:
            channel = grpc.secure_channel(arguments.target, grpc.ssl_channel_credentials())

        stub = health_pb2_grpc.HealthStub(channel)
        response = stub.Check(health_pb2.HealthCheckRequest(service=""), timeout=DEADLINE_SECONDS)
        if response.status == health_pb2.HealthCheckResponse.SERVING:
            print("SERVING")
            return 0
        print("NOT_SERVING")
        return 1
    except ValueError:
        print("INVALID_ARGUMENT")
        return 2
    except grpc.RpcError as error:
        print(_safe_rpc_category(error))
        return 1
    except Exception:
        print("INTERNAL")
        return 1
    finally:
        if channel is not None:
            try:
                channel.close()
            except Exception:
                pass


if __name__ == "__main__":
    raise SystemExit(main())
