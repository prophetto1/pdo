"""Agent identity core for Product Development Operations.

Public contract (stable for lift-out):

  Postgres identity:
    name, provider, model, instruction_path, personal_db_path,
    personal_memory_backend, personal_memory_ref, instruction_object_key,
    public_id, organization_id

  Personal memory:
    local work-copy SQLite turns, or R2 object (tenant-prefixed key) as SoR

Host (PDO FastAPI / Lia API) owns only:
  - auth / membership (before any blob get/put)
  - HTTP routes
  - injecting data_dir + postgres URL + optional blob_store

See EXTRACT_TO_LIA.md in this package.
"""

from __future__ import annotations

from app.agent_identity.home import (
    append_turn,
    ensure_agent_files,
    read_instruction,
    recent_turns,
)
from app.agent_identity.memory_locator import (
    MemoryLocator,
    locator_from_definition,
    materialize_personal_db,
    persist_personal_db,
    provision_personal_memory,
)
from app.agent_identity.model_call import chat_completion, resolve_llm_endpoint
from app.agent_identity.tenant_keys import (
    agent_instruction_key_parts,
    agent_memory_key_parts,
)

__all__ = [
    "MemoryLocator",
    "agent_instruction_key_parts",
    "agent_memory_key_parts",
    "append_turn",
    "chat_completion",
    "ensure_agent_files",
    "locator_from_definition",
    "materialize_personal_db",
    "persist_personal_db",
    "provision_personal_memory",
    "read_instruction",
    "recent_turns",
    "resolve_llm_endpoint",
]
