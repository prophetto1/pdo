"""Export the bounded provider OpenAPI surface and generated TypeScript types."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import sys
from typing import Any

from fastapi import FastAPI


REPOSITORY_ROOT = Path(__file__).resolve().parents[3]
API_ROOT = Path(__file__).resolve().parents[1]
if str(API_ROOT) not in sys.path:
    sys.path.insert(0, str(API_ROOT))
OPENAPI_OUTPUT = (
    REPOSITORY_ROOT / "packages/provider-catalog/generated/contracts/provider-api.v1.openapi.json"
)
TYPES_OUTPUT = (
    REPOSITORY_ROOT / "packages/provider-catalog/generated/contracts/provider-api.v1.generated.d.ts"
)
PATH_MARKERS = (
    "/provider-",
    "/service-roles",
    "/voice/",
    "/voice-sessions",
    "/runtime-binding",
)
_IDENTIFIER = re.compile(r"[^A-Za-z0-9_$]")


def _provider_app() -> FastAPI:
    from app.routes.agent_definitions import router as agent_definitions_router
    from app.routes.organization_voice import router as organization_voice_router
    from app.routes.provider_catalog import router as catalog_router
    from app.routes.provider_connections import router as connections_router
    from app.routes.service_roles import router as roles_router
    from app.routes.voice_sessions import router as voice_sessions_router

    app = FastAPI(title="PDO Provider Foundation API", version="1")
    app.include_router(catalog_router)
    app.include_router(connections_router)
    app.include_router(roles_router)
    app.include_router(agent_definitions_router)
    app.include_router(organization_voice_router)
    app.include_router(voice_sessions_router)
    return app


def _references(value: object) -> set[str]:
    result: set[str] = set()
    if isinstance(value, dict):
        ref = value.get("$ref")
        if isinstance(ref, str) and ref.startswith("#/components/schemas/"):
            result.add(ref.rsplit("/", 1)[-1])
        for item in value.values():
            result.update(_references(item))
    elif isinstance(value, list):
        for item in value:
            result.update(_references(item))
    return result


def build_openapi() -> dict[str, Any]:
    complete = _provider_app().openapi()
    paths = {
        path: operations
        for path, operations in complete["paths"].items()
        if any(marker in path for marker in PATH_MARKERS)
    }
    all_schemas = complete.get("components", {}).get("schemas", {})
    required = _references(paths)
    pending = list(required)
    while pending:
        name = pending.pop()
        schema = all_schemas.get(name)
        if schema is None:
            raise RuntimeError(f"OpenAPI references an unknown schema: {name}")
        for dependency in _references(schema) - required:
            required.add(dependency)
            pending.append(dependency)
    components: dict[str, object] = {
        "schemas": {name: all_schemas[name] for name in sorted(required)}
    }
    security_schemes = complete.get("components", {}).get("securitySchemes")
    if security_schemes:
        components["securitySchemes"] = security_schemes
    return {
        "openapi": complete["openapi"],
        "info": complete["info"],
        "paths": paths,
        "components": components,
    }


def _property_name(value: str) -> str:
    if re.fullmatch(r"[A-Za-z_$][A-Za-z0-9_$]*", value):
        return value
    return json.dumps(value)


def _type_name(value: str) -> str:
    cleaned = _IDENTIFIER.sub("_", value)
    if not cleaned or cleaned[0].isdigit():
        cleaned = f"Schema_{cleaned}"
    return cleaned


def _ts_type(schema: object, *, indent: int = 0) -> str:
    if not isinstance(schema, dict):
        return "unknown"
    ref = schema.get("$ref")
    if isinstance(ref, str):
        return _type_name(ref.rsplit("/", 1)[-1])
    if "const" in schema:
        return json.dumps(schema["const"], ensure_ascii=False)
    enum = schema.get("enum")
    if isinstance(enum, list):
        return " | ".join(json.dumps(item, ensure_ascii=False) for item in enum) or "never"
    for union_key in ("oneOf", "anyOf"):
        members = schema.get(union_key)
        if isinstance(members, list):
            return " | ".join(_ts_type(member, indent=indent) for member in members)
    members = schema.get("allOf")
    if isinstance(members, list):
        return " & ".join(_ts_type(member, indent=indent) for member in members)
    schema_type = schema.get("type")
    if isinstance(schema_type, list):
        return " | ".join(
            "null" if item == "null" else _ts_type({**schema, "type": item}, indent=indent)
            for item in schema_type
        )
    if schema_type == "null":
        return "null"
    if schema_type == "string":
        return "string"
    if schema_type in {"integer", "number"}:
        return "number"
    if schema_type == "boolean":
        return "boolean"
    if schema_type == "array":
        return f"ReadonlyArray<{_ts_type(schema.get('items', {}), indent=indent)}>"
    properties = schema.get("properties")
    if schema_type == "object" or isinstance(properties, dict):
        if not properties:
            additional = schema.get("additionalProperties")
            if isinstance(additional, dict):
                return f"Readonly<Record<string, {_ts_type(additional, indent=indent)}>>"
            return "Readonly<Record<string, unknown>>"
        required = set(schema.get("required") or [])
        padding = " " * indent
        child_padding = " " * (indent + 2)
        lines = ["{"]
        for name, value in properties.items():
            optional = "" if name in required else "?"
            lines.append(
                f"{child_padding}readonly {_property_name(name)}{optional}: "
                f"{_ts_type(value, indent=indent + 2)};"
            )
        additional = schema.get("additionalProperties")
        if isinstance(additional, dict):
            lines.append(
                f"{child_padding}readonly [key: string]: {_ts_type(additional, indent=indent + 2)};"
            )
        lines.append(f"{padding}}}")
        return "\n".join(lines)
    return "unknown"


def _success_schema(operation: dict[str, Any]) -> object:
    responses = operation.get("responses", {})
    for status in ("200", "201", "202", "204"):
        response = responses.get(status)
        if not isinstance(response, dict):
            continue
        content = response.get("content", {}).get("application/json", {})
        if isinstance(content, dict) and "schema" in content:
            return content["schema"]
        return {"type": "null"}
    return {"type": "unknown"}


def build_types(openapi: dict[str, Any]) -> str:
    lines = [
        "// Generated by services/api/scripts/export_provider_foundation_contract.py.",
        "// Do not edit by hand. Regenerate from the PDO FastAPI contracts.",
        "",
    ]
    schemas = openapi["components"]["schemas"]
    for name, schema in schemas.items():
        lines.append(f"export type {_type_name(name)} = {_ts_type(schema)};")
        lines.append("")
    lines.append("export interface ProviderApiOperations {")
    for path, operations in sorted(openapi["paths"].items()):
        for method, operation in sorted(operations.items()):
            if method.lower() not in {"get", "post", "put", "patch", "delete"}:
                continue
            request_schema = (
                operation.get("requestBody", {})
                .get("content", {})
                .get("application/json", {})
                .get("schema", {"type": "null"})
            )
            operation_key = f"{method.upper()} {path}"
            lines.extend(
                [
                    f"  readonly {json.dumps(operation_key)}: {{",
                    f"    readonly operationId: {json.dumps(operation.get('operationId', ''))};",
                    f"    readonly requestBody: {_ts_type(request_schema, indent=4)};",
                    f"    readonly response: {_ts_type(_success_schema(operation), indent=4)};",
                    "  };",
                ]
            )
    lines.extend(["}", ""])
    return "\n".join(lines)


def _json_bytes(value: object) -> bytes:
    return (json.dumps(value, indent=2, sort_keys=True, ensure_ascii=False) + "\n").encode()


def _write_or_check(path: Path, expected: bytes, *, check: bool) -> None:
    if check:
        actual = path.read_bytes() if path.exists() else b""
        if actual != expected:
            raise RuntimeError(f"generated provider contract is stale: {path}")
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(expected)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    openapi = build_openapi()
    _write_or_check(OPENAPI_OUTPUT, _json_bytes(openapi), check=args.check)
    _write_or_check(TYPES_OUTPUT, build_types(openapi).encode(), check=args.check)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except RuntimeError as error:
        print(error, file=sys.stderr)
        raise SystemExit(1) from error
