"""Session store — persists active session runs to JSON."""

import json
import time
import threading
import logging
import uuid
from pathlib import Path

from sqlalchemy import Float, ForeignKey, Integer, String, Text, Uuid, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Mapped, mapped_column, sessionmaker

from app.database import create_database_engine, normalize_database_url
from app.stores.base import Base
from app.stores.identity_db import ChatSession

log = logging.getLogger(__name__)


class SessionStore:
    def __init__(self, path: str, templates_dir: str | None = None):
        self._path = Path(path)
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._sessions: list[dict] = []
        self._next_id = 1
        self._lock = threading.Lock()
        self._callbacks: list = []
        self._templates: dict[str, dict] = {}
        self._load()

        # Warn about legacy file
        legacy = self._path.parent / "sessions.json"
        if legacy.exists() and legacy != self._path:
            log.info("Ignoring legacy sessions.json; Sessions uses %s", self._path.name)

        if templates_dir:
            self._load_templates(Path(templates_dir))

        # Load custom (user/agent-created) templates
        custom_path = self._path.parent / "custom_templates.json"
        if custom_path.exists():
            try:
                custom = json.loads(custom_path.read_text("utf-8"))
                for tmpl in (custom if isinstance(custom, list) else []):
                    tid = tmpl.get("id", "")
                    if tid:
                        tmpl["is_custom"] = True
                        self._templates[tid] = tmpl
                        log.info("Loaded custom template: %s", tid)
            except (json.JSONDecodeError, KeyError) as exc:
                log.warning("Failed to load custom templates: %s", exc)

    # --- Persistence ---

    def _load(self):
        if not self._path.exists():
            return
        try:
            raw = json.loads(self._path.read_text("utf-8"))
            if isinstance(raw, list):
                self._sessions = raw
                if self._sessions:
                    self._next_id = max(s["id"] for s in self._sessions) + 1
        except (json.JSONDecodeError, KeyError):
            self._sessions = []

    def _save(self):
        self._path.write_text(
            json.dumps(self._sessions, indent=2, ensure_ascii=False) + "\n",
            "utf-8",
        )

    # --- Templates ---

    def _load_templates(self, directory: Path):
        if not directory.exists():
            log.warning("Session templates directory not found: %s", directory)
            return
        for f in sorted(directory.glob("*.json")):
            try:
                tmpl = json.loads(f.read_text("utf-8"))
                tid = tmpl.get("id", f.stem)
                tmpl["id"] = tid
                tmpl.setdefault("is_custom", False)
                self._templates[tid] = tmpl
                log.info("Loaded session template: %s", tid)
            except (json.JSONDecodeError, KeyError) as exc:
                log.warning("Failed to load template %s: %s", f.name, exc)

    def get_templates(self, organization_id: str | None = None) -> list[dict]:
        del organization_id
        return list(self._templates.values())

    def get_template(self, template_id: str, organization_id: str | None = None) -> dict | None:
        del organization_id
        return self._templates.get(template_id)

    def save_custom_template(self, tmpl: dict, organization_id: str | None = None) -> dict:
        del organization_id
        custom_path = self._path.parent / "custom_templates.json"
        custom = []
        if custom_path.exists():
            try:
                custom = json.loads(custom_path.read_text("utf-8"))
            except (json.JSONDecodeError, KeyError):
                custom = []

        saved = dict(tmpl)
        saved["is_custom"] = True
        custom = [t for t in custom if t.get("id") != saved.get("id")]
        custom.append(saved)
        custom_path.write_text(json.dumps(custom, indent=2, ensure_ascii=False) + "\n", "utf-8")
        self._templates[saved["id"]] = saved
        return saved

    def delete_custom_template(self, template_id: str, organization_id: str | None = None) -> bool:
        del organization_id
        tmpl = self._templates.get(template_id)
        if not tmpl or not tmpl.get("is_custom"):
            return False

        custom_path = self._path.parent / "custom_templates.json"
        custom = []
        if custom_path.exists():
            try:
                custom = json.loads(custom_path.read_text("utf-8"))
            except (json.JSONDecodeError, KeyError):
                custom = []

        new_custom = [t for t in custom if t.get("id") != template_id]
        if len(new_custom) != len(custom):
            custom_path.write_text(json.dumps(new_custom, indent=2, ensure_ascii=False) + "\n", "utf-8")

        self._templates.pop(template_id, None)
        return True

    # --- Callbacks ---

    def on_change(self, callback):
        """Register a callback(action, session) on any change.
        action: 'create', 'update', 'complete', 'interrupt'."""
        self._callbacks.append(callback)

    def _fire(self, action: str, session: dict):
        for cb in self._callbacks:
            try:
                cb(action, session)
            except Exception:
                pass

    # --- Session lifecycle ---

    def create(
        self,
        template_id: str,
        channel: str,
        cast: dict,
        started_by: str,
        goal: str = "",
        *,
        chat_session_id: str | None = None,
        organization_id: str | None = None,
    ) -> dict | None:
        """Create and persist a new session run."""
        tmpl = self._templates.get(template_id)
        if not tmpl:
            return None

        with self._lock:
            # One active session per channel
            for s in self._sessions:
                if s.get("channel") == channel and s.get("state") in ("active", "waiting", "paused"):
                    return None

            session = {
                "id": self._next_id,
                "template_id": template_id,
                "template_name": tmpl.get("name", template_id),
                "channel": channel,
                "cast": cast,
                "state": "active",
                "current_phase": 0,
                "current_turn": 0,
                "started_by": started_by,
                "started_at": time.time(),
                "updated_at": time.time(),
                "last_message_id": None,
                "output_message_id": None,
                "goal": goal.strip()[:500],
            }
            if chat_session_id is not None:
                session["chat_session_id"] = str(chat_session_id)
            if organization_id is not None:
                session["organization_id"] = str(organization_id)
            self._next_id += 1
            self._sessions.append(session)
            self._save()

        self._fire("create", session)
        return session

    def get(self, session_id: int) -> dict | None:
        with self._lock:
            for s in self._sessions:
                if s["id"] == session_id:
                    return dict(s)
            return None

    def get_active(self, channel: str, chat_session_id: str | None = None) -> dict | None:
        """Get the active/waiting/paused session for a channel."""
        with self._lock:
            for s in self._sessions:
                if (
                    s.get("channel") == channel
                    and s.get("state") in ("active", "waiting", "paused")
                    and (
                        chat_session_id is None
                        or str(s.get("chat_session_id", "")) == str(chat_session_id)
                    )
                ):
                    return dict(s)
            return None

    def list_all(
        self,
        channel: str | None = None,
        chat_session_id: str | None = None,
    ) -> list[dict]:
        with self._lock:
            result = list(self._sessions)
        if channel:
            result = [s for s in result if s.get("channel") == channel]
        if chat_session_id is not None:
            result = [
                s for s in result
                if str(s.get("chat_session_id", "")) == str(chat_session_id)
            ]
        return result

    def advance_turn(self, session_id: int, message_id: int | None = None) -> dict | None:
        """Advance to the next turn within the current phase."""
        with self._lock:
            session = self._find(session_id)
            if not session or session["state"] not in ("active", "waiting"):
                return None
            session["current_turn"] += 1
            session["state"] = "active"
            session["updated_at"] = time.time()
            if message_id is not None:
                session["last_message_id"] = message_id
            self._save()
            result = dict(session)
        self._fire("update", result)
        return result

    def advance_phase(self, session_id: int, message_id: int | None = None) -> dict | None:
        """Advance to the next phase, resetting turn to 0."""
        with self._lock:
            session = self._find(session_id)
            if not session or session["state"] not in ("active", "waiting"):
                return None
            session["current_phase"] += 1
            session["current_turn"] = 0
            session["state"] = "active"
            session["updated_at"] = time.time()
            if message_id is not None:
                session["last_message_id"] = message_id
            self._save()
            result = dict(session)
        self._fire("update", result)
        return result

    def set_waiting(self, session_id: int, agent: str) -> dict | None:
        """Mark session as waiting on a specific agent."""
        with self._lock:
            session = self._find(session_id)
            if not session:
                return None
            session["state"] = "waiting"
            session["waiting_on"] = agent
            session["updated_at"] = time.time()
            self._save()
            result = dict(session)
        self._fire("update", result)
        return result

    def pause(self, session_id: int) -> dict | None:
        """Pause session (human interruption)."""
        with self._lock:
            session = self._find(session_id)
            if not session or session["state"] not in ("active", "waiting"):
                return None
            session["state"] = "paused"
            session["updated_at"] = time.time()
            self._save()
            result = dict(session)
        self._fire("update", result)
        return result

    def resume(self, session_id: int) -> dict | None:
        """Resume a paused session."""
        with self._lock:
            session = self._find(session_id)
            if not session or session["state"] != "paused":
                return None
            session["state"] = "active"
            session["updated_at"] = time.time()
            self._save()
            result = dict(session)
        self._fire("update", result)
        return result

    def complete(self, session_id: int, output_message_id: int | None = None) -> dict | None:
        """Mark session as complete."""
        with self._lock:
            session = self._find(session_id)
            if not session:
                return None
            session["state"] = "complete"
            session["updated_at"] = time.time()
            if output_message_id is not None:
                session["output_message_id"] = output_message_id
            self._save()
            result = dict(session)
        self._fire("complete", result)
        return result

    def interrupt(self, session_id: int, reason: str = "ended by user") -> dict | None:
        """End session early."""
        with self._lock:
            session = self._find(session_id)
            if not session or session["state"] in ("complete", "interrupted"):
                return None
            session["state"] = "interrupted"
            session["interrupt_reason"] = reason
            session["updated_at"] = time.time()
            self._save()
            result = dict(session)
        self._fire("interrupt", result)
        return result

    def _find(self, session_id: int) -> dict | None:
        """Find session by ID (caller must hold lock)."""
        for s in self._sessions:
            if s["id"] == session_id:
                return s
        return None


def validate_session_template(tmpl: dict) -> list[str]:
    """Validate a session template dict. Returns list of errors (empty = valid)."""
    errors = []

    if not isinstance(tmpl, dict):
        return ["Template must be a JSON object"]

    if not tmpl.get("name") or not isinstance(tmpl.get("name"), str):
        errors.append("Missing or invalid 'name' (string required)")

    roles = tmpl.get("roles", [])
    if not isinstance(roles, list) or len(roles) == 0:
        errors.append("'roles' must be a non-empty array")
    elif len(roles) > 6:
        errors.append(f"Too many roles ({len(roles)}, max 6)")

    phases = tmpl.get("phases", [])
    if not isinstance(phases, list) or len(phases) == 0:
        errors.append("'phases' must be a non-empty array")
    elif len(phases) > 6:
        errors.append(f"Too many phases ({len(phases)}, max 6)")

    roles_set = set(roles) if isinstance(roles, list) else set()
    output_count = 0

    for i, phase in enumerate(phases if isinstance(phases, list) else []):
        if not isinstance(phase, dict):
            errors.append(f"Phase {i + 1}: must be an object")
            continue
        if not phase.get("name"):
            errors.append(f"Phase {i + 1}: missing 'name'")
        participants = phase.get("participants", [])
        if not isinstance(participants, list) or len(participants) == 0:
            errors.append(f"Phase {i + 1}: 'participants' must be a non-empty array")
        elif len(participants) > 4:
            errors.append(f"Phase {i + 1}: too many participants ({len(participants)}, max 4)")
        for p in (participants if isinstance(participants, list) else []):
            if p not in roles_set:
                errors.append(f"Phase {i + 1}: participant '{p}' not in roles list")
        prompt = phase.get("prompt", "")
        if isinstance(prompt, str) and len(prompt) > 200:
            errors.append(f"Phase {i + 1}: prompt too long ({len(prompt)} chars, max 200)")
        if phase.get("is_output"):
            output_count += 1

    if output_count == 0 and isinstance(phases, list) and len(phases) > 0:
        errors.append("No phase marked as 'is_output: true'")
    elif output_count > 1:
        errors.append(f"Multiple phases marked as output ({output_count}, expected 1)")

    return errors


def _uuid(value: str | uuid.UUID) -> uuid.UUID:
    return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))


class SessionRun(Base):
    __tablename__ = "session_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    organization_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    chat_session_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(), ForeignKey("chat_sessions.id", ondelete="CASCADE"), nullable=False, index=True
    )
    template_id: Mapped[str] = mapped_column(String(120), nullable=False)
    template_name: Mapped[str] = mapped_column(String(200), nullable=False)
    channel: Mapped[str] = mapped_column(String(80), nullable=False, default="general")
    cast_json: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    state: Mapped[str] = mapped_column(String(40), nullable=False, default="active")
    current_phase: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    current_turn: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    started_by: Mapped[str] = mapped_column(String(120), nullable=False)
    started_at: Mapped[float] = mapped_column(Float, nullable=False, default=time.time)
    updated_at: Mapped[float] = mapped_column(Float, nullable=False, default=time.time)
    last_message_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    output_message_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    goal: Mapped[str] = mapped_column(Text, nullable=False, default="")
    waiting_on: Mapped[str | None] = mapped_column(String(120), nullable=True)
    interrupt_reason: Mapped[str | None] = mapped_column(Text, nullable=True)


class SessionCustomTemplate(Base):
    __tablename__ = "session_custom_templates"

    organization_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(), ForeignKey("organizations.id", ondelete="CASCADE"), primary_key=True
    )
    template_id: Mapped[str] = mapped_column(String(120), primary_key=True)
    body: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    created_at: Mapped[float] = mapped_column(Float, nullable=False, default=time.time)
    updated_at: Mapped[float] = mapped_column(Float, nullable=False, default=time.time)


class SqlAlchemySessionStore:
    def __init__(
        self,
        database_url: str | Engine,
        templates_dir: str | None = None,
        *,
        chat_session_id: str | uuid.UUID | None = None,
        organization_id: str | uuid.UUID | None = None,
    ):
        if isinstance(database_url, Engine):
            self._engine = database_url
        else:
            url = normalize_database_url(database_url)
            if not url:
                raise ValueError("database_url is required")
            self._engine = create_database_engine(url)
        self._sessions = sessionmaker(
            bind=self._engine,
            autoflush=False,
            expire_on_commit=False,
            future=True,
        )
        self._templates: dict[str, dict] = {}
        self._callbacks: list = []
        self._chat_session_id = _uuid(chat_session_id) if chat_session_id is not None else None
        self._organization_id = _uuid(organization_id) if organization_id is not None else None
        self._lock = threading.RLock()
        if templates_dir:
            self._load_templates(Path(templates_dir))

    def for_chat_session(
        self,
        chat_session_id: str | uuid.UUID,
        *,
        organization_id: str | uuid.UUID | None = None,
    ) -> "SqlAlchemySessionStore":
        clone = SqlAlchemySessionStore(
            self._engine,
            chat_session_id=chat_session_id,
            organization_id=organization_id or self._organization_id,
        )
        clone._templates = dict(self._templates)
        return clone

    def _load_templates(self, directory: Path):
        if not directory.exists():
            log.warning("Session templates directory not found: %s", directory)
            return
        for f in sorted(directory.glob("*.json")):
            try:
                tmpl = json.loads(f.read_text("utf-8"))
                tid = tmpl.get("id", f.stem)
                tmpl["id"] = tid
                tmpl.setdefault("is_custom", False)
                self._templates[tid] = tmpl
            except (json.JSONDecodeError, KeyError) as exc:
                log.warning("Failed to load template %s: %s", f.name, exc)

    def on_change(self, callback):
        self._callbacks.append(callback)

    def _fire(self, action: str, session: dict):
        for cb in self._callbacks:
            try:
                cb(action, session)
            except Exception:
                pass

    def _resolve_chat_session(self, chat_session_id: str | uuid.UUID | None) -> uuid.UUID:
        resolved = _uuid(chat_session_id) if chat_session_id is not None else self._chat_session_id
        if resolved is None:
            raise TypeError("chat_session_id is required")
        return resolved

    def _workspace_for_chat(
        self,
        session,
        chat_session_id: uuid.UUID,
        organization_id: str | uuid.UUID | None,
    ) -> uuid.UUID:
        if organization_id is not None:
            return _uuid(organization_id)
        if self._organization_id is not None:
            return self._organization_id
        found = session.scalar(
            select(ChatSession.organization_id).where(ChatSession.id == chat_session_id)
        )
        if found is None:
            raise ValueError("chat session not found")
        return found

    def _resolve_workspace(self, organization_id: str | uuid.UUID | None) -> uuid.UUID:
        resolved = _uuid(organization_id) if organization_id is not None else self._organization_id
        if resolved is None:
            raise TypeError("organization_id is required")
        return resolved

    def get_templates(self, organization_id: str | uuid.UUID | None = None) -> list[dict]:
        templates = [dict(t) for t in self._templates.values()]
        resolved_workspace = _uuid(organization_id) if organization_id is not None else self._organization_id
        if resolved_workspace is None:
            return templates
        with self._lock, self._sessions() as session:
            rows = session.scalars(
                select(SessionCustomTemplate)
                .where(SessionCustomTemplate.organization_id == resolved_workspace)
                .order_by(SessionCustomTemplate.template_id)
            ).all()
            templates.extend(self._template_dict(row) for row in rows)
            return templates

    def get_template(
        self,
        template_id: str,
        organization_id: str | uuid.UUID | None = None,
    ) -> dict | None:
        tid = str(template_id or "")
        if tid in self._templates:
            return dict(self._templates[tid])
        resolved_workspace = _uuid(organization_id) if organization_id is not None else self._organization_id
        if resolved_workspace is None:
            return None
        with self._lock, self._sessions() as session:
            row = session.get(SessionCustomTemplate, (resolved_workspace, tid))
            return self._template_dict(row) if row else None

    def save_custom_template(
        self,
        tmpl: dict,
        organization_id: str | uuid.UUID | None = None,
    ) -> dict:
        resolved_workspace = self._resolve_workspace(organization_id)
        saved = dict(tmpl)
        saved["id"] = str(saved.get("id") or "").strip()
        if not saved["id"]:
            raise ValueError("template id is required")
        saved["is_custom"] = True
        now = time.time()
        with self._lock, self._sessions() as session:
            row = session.get(SessionCustomTemplate, (resolved_workspace, saved["id"]))
            if row is None:
                row = SessionCustomTemplate(
                    organization_id=resolved_workspace,
                    template_id=saved["id"],
                    created_at=now,
                )
                session.add(row)
            row.body = saved
            row.updated_at = now
            session.commit()
            return self._template_dict(row)

    def delete_custom_template(
        self,
        template_id: str,
        organization_id: str | uuid.UUID | None = None,
    ) -> bool:
        resolved_workspace = self._resolve_workspace(organization_id)
        with self._lock, self._sessions() as session:
            row = session.get(SessionCustomTemplate, (resolved_workspace, str(template_id)))
            if row is None:
                return False
            session.delete(row)
            session.commit()
            return True

    def create(
        self,
        template_id: str,
        channel: str,
        cast: dict,
        started_by: str,
        goal: str = "",
        *,
        chat_session_id: str | uuid.UUID | None = None,
        organization_id: str | uuid.UUID | None = None,
    ) -> dict | None:
        resolved_chat = self._resolve_chat_session(chat_session_id)
        with self._lock, self._sessions() as session:
            resolved_workspace = self._workspace_for_chat(session, resolved_chat, organization_id)
            tmpl = self.get_template(template_id, organization_id=resolved_workspace)
            if not tmpl:
                return None
            existing = session.scalar(
                select(SessionRun).where(
                    SessionRun.chat_session_id == resolved_chat,
                    SessionRun.channel == channel,
                    SessionRun.state.in_(("active", "waiting", "paused")),
                )
            )
            if existing is not None:
                return None
            now = time.time()
            row = SessionRun(
                organization_id=resolved_workspace,
                chat_session_id=resolved_chat,
                template_id=template_id,
                template_name=tmpl.get("name", template_id),
                channel=channel,
                cast_json=dict(cast),
                state="active",
                current_phase=0,
                current_turn=0,
                started_by=started_by,
                started_at=now,
                updated_at=now,
                goal=str(goal or "").strip()[:500],
            )
            session.add(row)
            session.commit()
            result = self._dict(row)
        self._fire("create", result)
        return result

    def get(self, session_id: int) -> dict | None:
        with self._lock, self._sessions() as session:
            row = session.get(SessionRun, int(session_id))
            return self._dict(row) if row else None

    def get_active(
        self,
        channel: str,
        chat_session_id: str | uuid.UUID | None = None,
    ) -> dict | None:
        resolved_chat = _uuid(chat_session_id) if chat_session_id is not None else self._chat_session_id
        with self._lock, self._sessions() as session:
            stmt = select(SessionRun).where(
                SessionRun.channel == channel,
                SessionRun.state.in_(("active", "waiting", "paused")),
            )
            if resolved_chat is not None:
                stmt = stmt.where(SessionRun.chat_session_id == resolved_chat)
            row = session.scalar(stmt.order_by(SessionRun.updated_at.desc()).limit(1))
            return self._dict(row) if row else None

    def list_all(
        self,
        channel: str | None = None,
        chat_session_id: str | uuid.UUID | None = None,
    ) -> list[dict]:
        resolved_chat = _uuid(chat_session_id) if chat_session_id is not None else self._chat_session_id
        with self._lock, self._sessions() as session:
            stmt = select(SessionRun).order_by(SessionRun.started_at, SessionRun.id)
            if resolved_chat is not None:
                stmt = stmt.where(SessionRun.chat_session_id == resolved_chat)
            if channel:
                stmt = stmt.where(SessionRun.channel == channel)
            rows = session.scalars(stmt).all()
            return [self._dict(row) for row in rows]

    def advance_turn(self, session_id: int, message_id: int | None = None) -> dict | None:
        def mut(row: SessionRun) -> None:
            if row.state not in ("active", "waiting"):
                raise ValueError("not active")
            row.current_turn += 1
            row.state = "active"
            if message_id is not None:
                row.last_message_id = message_id

        return self._mutate(session_id, "update", mut)

    def advance_phase(self, session_id: int, message_id: int | None = None) -> dict | None:
        def mut(row: SessionRun) -> None:
            if row.state not in ("active", "waiting"):
                raise ValueError("not active")
            row.current_phase += 1
            row.current_turn = 0
            row.state = "active"
            if message_id is not None:
                row.last_message_id = message_id

        return self._mutate(session_id, "update", mut)

    def set_waiting(self, session_id: int, agent: str) -> dict | None:
        def mut(row: SessionRun) -> None:
            row.state = "waiting"
            row.waiting_on = agent

        return self._mutate(session_id, "update", mut)

    def pause(self, session_id: int) -> dict | None:
        def mut(row: SessionRun) -> None:
            if row.state not in ("active", "waiting"):
                raise ValueError("not active")
            row.state = "paused"

        return self._mutate(session_id, "update", mut)

    def resume(self, session_id: int) -> dict | None:
        def mut(row: SessionRun) -> None:
            if row.state != "paused":
                raise ValueError("not paused")
            row.state = "active"

        return self._mutate(session_id, "update", mut)

    def complete(self, session_id: int, output_message_id: int | None = None) -> dict | None:
        def mut(row: SessionRun) -> None:
            row.state = "complete"
            if output_message_id is not None:
                row.output_message_id = output_message_id

        return self._mutate(session_id, "complete", mut)

    def interrupt(self, session_id: int, reason: str = "ended by user") -> dict | None:
        def mut(row: SessionRun) -> None:
            if row.state in ("complete", "interrupted"):
                raise ValueError("already ended")
            row.state = "interrupted"
            row.interrupt_reason = reason

        return self._mutate(session_id, "interrupt", mut)

    def _mutate(self, session_id: int, action: str, mutator) -> dict | None:
        with self._lock, self._sessions() as session:
            row = session.get(SessionRun, int(session_id))
            if row is None:
                return None
            try:
                mutator(row)
            except ValueError:
                return None
            row.updated_at = time.time()
            session.commit()
            result = self._dict(row)
        self._fire(action, result)
        return result

    def _template_dict(self, row: SessionCustomTemplate) -> dict:
        body = dict(row.body or {})
        body["id"] = row.template_id
        body["is_custom"] = True
        return body

    def _dict(self, row: SessionRun) -> dict:
        result = {
            "id": row.id,
            "organization_id": str(row.organization_id),
            "chat_session_id": str(row.chat_session_id),
            "template_id": row.template_id,
            "template_name": row.template_name,
            "channel": row.channel,
            "cast": dict(row.cast_json or {}),
            "state": row.state,
            "current_phase": row.current_phase,
            "current_turn": row.current_turn,
            "started_by": row.started_by,
            "started_at": row.started_at,
            "updated_at": row.updated_at,
            "last_message_id": row.last_message_id,
            "output_message_id": row.output_message_id,
            "goal": row.goal,
        }
        if row.waiting_on:
            result["waiting_on"] = row.waiting_on
        if row.interrupt_reason:
            result["interrupt_reason"] = row.interrupt_reason
        return result
