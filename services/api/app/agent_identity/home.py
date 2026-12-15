"""Project-bound local home for a named agent: instructions and personal memory.

Postgres holds identity (name, provider, model, paths).
This module ensures the instruction file and personal SQLite .db exist and are used.
"""

from __future__ import annotations

from contextlib import closing
import sqlite3
from pathlib import Path

DEFAULT_INSTRUCTION = """You are a helpful agent.

Follow the user's instructions carefully. Be concise unless asked for detail.
"""


def agent_home_dir(
    data_dir: str | Path,
    *,
    organization_id: str,
    project_id: str,
    name: str,
) -> Path:
    safe_organization = str(organization_id).replace("\\", "/").split("/")[-1]
    safe_project = str(project_id).replace("\\", "/").split("/")[-1]
    safe_name = str(name).strip().casefold()
    return Path(data_dir).resolve() / "agents" / safe_organization / safe_project / safe_name


def ensure_agent_files(
    data_dir: str | Path,
    *,
    organization_id: str,
    project_id: str,
    name: str,
    instruction_text: str | None = None,
) -> dict[str, str]:
    """Create instructions.md + memory.db under the agent home. Returns absolute paths."""
    home = agent_home_dir(
        data_dir,
        organization_id=organization_id,
        project_id=project_id,
        name=name,
    )
    home.mkdir(parents=True, exist_ok=True)
    instruction_path = home / "instructions.md"
    personal_db_path = home / "memory.db"

    if not instruction_path.exists():
        instruction_path.write_text(
            (instruction_text if instruction_text is not None else DEFAULT_INSTRUCTION).strip()
            + "\n",
            encoding="utf-8",
        )

    _ensure_personal_db(personal_db_path)
    return {
        "home_dir": str(home),
        "instruction_path": str(instruction_path.resolve()),
        "personal_db_path": str(personal_db_path.resolve()),
    }


def read_instruction(instruction_path: str | Path) -> str:
    path = Path(instruction_path)
    if not path.is_file():
        return DEFAULT_INSTRUCTION
    text = path.read_text(encoding="utf-8").strip()
    return text or DEFAULT_INSTRUCTION


def _ensure_personal_db(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(str(path))) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS turns (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                role TEXT NOT NULL,
                content TEXT NOT NULL,
                created_at REAL NOT NULL
            )
            """
        )
        conn.commit()


def append_turn(personal_db_path: str | Path, *, role: str, content: str) -> None:
    import time

    path = Path(personal_db_path)
    _ensure_personal_db(path)
    with closing(sqlite3.connect(str(path))) as conn:
        conn.execute(
            "INSERT INTO turns (role, content, created_at) VALUES (?, ?, ?)",
            (role, content, time.time()),
        )
        conn.commit()


def recent_turns(personal_db_path: str | Path, *, limit: int = 20) -> list[dict[str, str]]:
    path = Path(personal_db_path)
    if not path.is_file():
        return []
    _ensure_personal_db(path)
    with closing(sqlite3.connect(str(path))) as conn:
        rows = conn.execute(
            "SELECT role, content FROM turns ORDER BY id DESC LIMIT ?",
            (int(limit),),
        ).fetchall()
    rows = list(reversed(rows))
    return [{"role": str(r), "content": str(c)} for r, c in rows]
