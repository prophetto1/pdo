"""PDO-issued private memory bridge. Model tools are read/status only.

The signed scope is issued after runtime authorization. The automatic wrapper
protocol accepts original authenticated delivery evidence; it is not an MCP tool.
Provider credentials are loaded only in this process, never in Codex config.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
from pathlib import Path
import sys
from typing import Any
import uuid

if __package__ in {None, ""}:
    # Running this file by absolute path otherwise makes app/mcp shadow the
    # installed MCP SDK's top-level package.
    app_directory = Path(__file__).resolve().parent
    sys.path[:] = [entry for entry in sys.path if Path(entry).resolve() != app_directory]
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.pdo_repository import PdoRepositoryError, load_pdo_repository_state
from app.product_memory import ProductMemory, ProductMemoryError, ProductMemoryScope
from app.runtime.memory_delivery import delivery_memory_source, memory_source_id

BINDING_ENV = "PDO_PRIVATE_MEMORY_BINDING"
BRIDGE_ENV_KEYS = (BINDING_ENV, "PDO_LIA_MEMORY_ACCESS_FILE", "PDO_LIA_MEMORY_COMMAND",
                   "TSX_TSCONFIG_PATH", "PYTHONUTF8", "PYTHONIOENCODING")
_BINDING_KEYS = {"version", "organization_id", "project_id", "chat_id", "actor_id",
                 "organization_public_id", "project_public_id", "repository_id",
                 "repository_root", "database", "runtime_id"}


def _encode(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _access(path: str, bank: str) -> tuple[str, str]:
    try:
        access_path = Path(path)
        if not access_path.is_absolute() or access_path.stat().st_size > 1_048_576:
            raise ValueError()
        access = json.loads(access_path.read_text(encoding="utf-8"))
        rows = [row for row in access["scopes"] if row.get("product") == "pdo"]
        if (len(rows) != 1 or not isinstance(rows[0].get("banks"), list)
                or bank not in rows[0]["banks"]):
            raise ValueError()
        token, endpoint = rows[0]["token"], access["endpoint"]
        if not isinstance(token, str) or not token or not isinstance(endpoint, str) or not endpoint:
            raise ValueError()
        return token, endpoint
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        raise ProductMemoryError("memory.scope_access_denied") from None


def _scope(binding: dict[str, Any]) -> ProductMemoryScope:
    if set(binding) != _BINDING_KEYS or binding["version"] != 1:
        raise ProductMemoryError("memory.binding_invalid")
    if any(not isinstance(binding[key], str) or not binding[key].strip()
           for key in _BINDING_KEYS - {"version"}):
        raise ProductMemoryError("memory.binding_invalid")
    try:
        for key in ("organization_id", "project_id", "chat_id"):
            if str(uuid.UUID(binding[key])) != binding[key]:
                raise ValueError()
    except ValueError:
        raise ProductMemoryError("memory.binding_invalid") from None
    return ProductMemoryScope(product="pdo", organization_id=binding["organization_id"],
                              project_id=binding["project_id"], agent_id=binding["actor_id"],
                              collective_read=True)


def issue_binding(binding: dict[str, Any], *, access_file: str) -> str:
    """The runtime owner calls this after authorizing the exact project/actor."""
    scope = _scope(binding)
    token, _endpoint = _access(access_file, scope.binding()["providerReference"])
    signature = hmac.new(token.encode(), b"pdo-codex-memory-v1\0" + _encode(binding), hashlib.sha256).hexdigest()
    return json.dumps({"binding": binding, "signature": signature}, separators=(",", ":"))


class PrivateMemoryBridge:
    def __init__(self) -> None:
        try:
            envelope = json.loads(os.environ[BINDING_ENV])
            binding = envelope["binding"]
            self.scope = _scope(binding)
            token, endpoint = _access(os.environ["PDO_LIA_MEMORY_ACCESS_FILE"],
                                      self.scope.binding()["providerReference"])
            expected = hmac.new(token.encode(), b"pdo-codex-memory-v1\0" + _encode(binding), hashlib.sha256).hexdigest()
            if not hmac.compare_digest(expected, envelope["signature"]):
                raise ValueError()
            state = load_pdo_repository_state(binding["repository_root"])
            if (state.manifest["organization_public_id"] != binding["organization_public_id"]
                    or state.manifest["project_public_id"] != binding["project_public_id"]
                    or state.manifest["repository_id"] != binding["repository_id"]):
                raise ValueError()
            bundles = [item for item in state.agents if item.agent_id == binding["actor_id"]]
            expected_db = state.repository_root / ".pdo" / "agents" / binding["actor_id"] / "memory.db"
            if (len(bundles) != 1 or Path(binding["database"]) != expected_db
                    or bundles[0].memory_db_path != expected_db
                    or not expected_db.is_file() or expected_db.is_symlink()
                    or getattr(os.path, "isjunction", lambda _p: False)(expected_db)):
                raise ValueError()
            self.binding = binding
            # This process alone receives the provider token. The child host's
            # own allowlist prevents forwarding the rest of the runtime state.
            os.environ["PDO_LIA_MEMORY_TOKEN"] = token
            os.environ["PDO_LIA_MEMORY_ENDPOINT"] = endpoint
            os.environ["PDO_LIA_MEMORY_PRODUCT"] = "pdo"
            self.memory = ProductMemory.from_environment(scope=self.scope, database=expected_db)
            if self.memory is None:
                raise ProductMemoryError("memory.provider_not_configured")
        except ProductMemoryError:
            raise
        except (KeyError, TypeError, ValueError, OSError, PdoRepositoryError):
            raise ProductMemoryError("memory.binding_invalid") from None

    def recall(self, query: str, *, collective: bool = False, source_id: str = "manual-recall") -> str:
        return self.memory.recall(query, collective=collective,
                                  chat_id=self.binding["chat_id"], source_id=source_id)

    def _source(self, request: dict[str, Any]) -> dict[str, str]:
        payload = request.get("delivery")
        source = delivery_memory_source(payload, chat_id=self.binding["chat_id"]) if isinstance(payload, dict) else None
        if source is None or not str(payload.get("queue_id") or "").strip():
            raise ProductMemoryError("memory.original_source_missing")
        return source

    def _receipt(self, source: dict[str, str], *, delivery: dict[str, Any], run_id: str) -> None:
        # Existing private DB, not a second identity or conversation authority.
        with self.memory._database_session() as connection:
            connection.execute("""CREATE TABLE IF NOT EXISTS pdo_codex_sources (
                binding_id TEXT NOT NULL, source_id TEXT NOT NULL, source_json TEXT NOT NULL,
                delivery_id TEXT NOT NULL, runtime_id TEXT NOT NULL, run_id TEXT NOT NULL,
                PRIMARY KEY(binding_id, source_id))""")
            key = (self.scope.binding()["id"], memory_source_id(source))
            encoded = _encode(source).decode()
            prior = connection.execute("SELECT source_json FROM pdo_codex_sources WHERE binding_id=? AND source_id=?", key).fetchone()
            if prior and prior[0] != encoded:
                raise ProductMemoryError("memory.source_conflict")
            connection.execute("INSERT OR IGNORE INTO pdo_codex_sources VALUES (?,?,?,?,?,?)",
                               (*key, encoded, delivery["queue_id"], self.binding["runtime_id"], run_id))

    def automatic(self, request: dict[str, Any]) -> dict[str, Any]:
        operation = request.get("operation")
        if operation == "status":
            return self.memory.status()
        if operation not in {"prepare", "complete"}:
            raise ProductMemoryError("memory.operation_denied")
        source = self._source(request)
        source_id = memory_source_id(source)
        if operation == "prepare":
            # Durable completed output is replayable even if provider retention
            # is pending. Do not ask the model to invent a second answer.
            with self.memory._database_session() as connection:
                row = connection.execute(
                    "SELECT request_json FROM product_memory_captures WHERE binding_id=? "
                    "AND json_extract(request_json,'$.metadata.chat_id')=? "
                    "AND json_extract(request_json,'$.metadata.source_id')=? LIMIT 1",
                    (self.scope.binding()["id"], self.binding["chat_id"], source_id),
                ).fetchone()
            if row:
                capture = json.loads(row[0])
                if capture["transcript"][0]["content"] != source["text"]:
                    raise ProductMemoryError("memory.source_conflict")
                return {"cached_response": capture["transcript"][1]["content"], "context": ""}
            contexts, errors = [], []
            for collective in (False, True):
                try:
                    contexts.append(self.recall(source["text"], collective=collective, source_id=source_id))
                except ProductMemoryError as exc:
                    errors.append(str(exc))
            return {"context": "\n\n".join(value for value in contexts if value), "errors": errors}
        assistant = request.get("assistant")
        run_id = request.get("run_id")
        if (request.get("stop_reason") != "end_turn" or not isinstance(assistant, str)
                or not assistant.strip() or not isinstance(run_id, str) or not run_id.strip()):
            raise ProductMemoryError("memory.incomplete_turn")
        self._receipt(source, delivery=request["delivery"], run_id=run_id)
        operation_id = self.memory.capture(user=source["text"], assistant=assistant,
                                          chat_id=self.binding["chat_id"], source_id=source_id,
                                          run_id=self.binding["runtime_id"] + ":" + run_id)
        return {"operation_id": operation_id, "status": self.memory.status()}


def create_mcp_server():
    from mcp.server.fastmcp import FastMCP
    server = FastMCP("PDO scoped memory", log_level="ERROR")

    @server.tool()
    def recall(query: str, project_shared: bool = False) -> dict[str, Any]:
        """Recall evidence for this agent, or explicitly published project memory."""
        try:
            return {"context": PrivateMemoryBridge().recall(query, collective=project_shared)}
        except ProductMemoryError as exc:
            return {"context": "", "error": str(exc)}

    @server.tool()
    def status() -> dict[str, Any]:
        """Report this agent's durable capture and retention state."""
        try:
            return PrivateMemoryBridge().memory.status()
        except ProductMemoryError as exc:
            return {"error": str(exc)}

    return server


def main() -> int:
    if sys.argv[1:] == ["--automatic"]:
        try:
            raw = sys.stdin.read(1_048_577)
            if len(raw) > 1_048_576:
                raise ValueError()
            request = json.loads(raw)
            if not isinstance(request, dict):
                raise ValueError()
            result = PrivateMemoryBridge().automatic(request)
            output = {"ok": True, "result": result}
        except ProductMemoryError as exc:
            output = {"ok": False, "error": str(exc)}
        except Exception:
            output = {"ok": False, "error": "memory.bridge_failed"}
        print(json.dumps(output, ensure_ascii=True))
        return 0
    if sys.argv[1:]:
        return 2
    create_mcp_server().run(transport="stdio")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
