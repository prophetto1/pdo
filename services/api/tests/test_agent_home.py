from pathlib import Path

from app.agent_identity.home import append_turn, ensure_agent_files, read_instruction, recent_turns
from app.agent_identity.model_call import resolve_llm_endpoint


def test_resolve_llm_endpoint_openrouter(monkeypatch):
    monkeypatch.delenv("PDO_AGENT_LLM_BASE_URL", raising=False)
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-or-key")
    base, key = resolve_llm_endpoint(provider="openrouter")
    assert base == "https://openrouter.ai/api/v1"
    assert key == "test-or-key"


def test_resolve_llm_endpoint_global_override(monkeypatch):
    monkeypatch.setenv("PDO_AGENT_LLM_BASE_URL", "https://openrouter.ai/api/v1")
    monkeypatch.setenv("PDO_AGENT_LLM_API_KEY", "gateway-key")
    base, key = resolve_llm_endpoint(provider="openai")
    assert "openrouter.ai" in base
    assert key == "gateway-key"


def test_ensure_agent_files_and_turns(tmp_path: Path):
    files = ensure_agent_files(
        tmp_path,
        organization_id="org-1",
        project_id="project-1",
        name="kathleen",
        instruction_text="You are Kathleen.",
    )
    assert Path(files["instruction_path"]).is_file()
    assert Path(files["personal_db_path"]).is_file()
    assert "Kathleen" in read_instruction(files["instruction_path"])

    append_turn(files["personal_db_path"], role="user", content="hello")
    append_turn(files["personal_db_path"], role="assistant", content="hi")
    turns = recent_turns(files["personal_db_path"], limit=10)
    assert turns == [
        {"role": "user", "content": "hello"},
        {"role": "assistant", "content": "hi"},
    ]

    # Same name → same paths (stable home)
    again = ensure_agent_files(
        tmp_path,
        organization_id="org-1",
        project_id="project-1",
        name="kathleen",
    )
    assert again["personal_db_path"] == files["personal_db_path"]
    assert len(recent_turns(again["personal_db_path"])) == 2

    sibling = ensure_agent_files(
        tmp_path,
        organization_id="org-1",
        project_id="project-2",
        name="kathleen",
    )
    assert sibling["personal_db_path"] != files["personal_db_path"]
    assert recent_turns(sibling["personal_db_path"]) == []
