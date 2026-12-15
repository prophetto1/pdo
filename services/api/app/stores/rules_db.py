"""SQLAlchemy-backed rules store for the Board rules slice."""

from __future__ import annotations

import threading
import time
import uuid

from sqlalchemy import Float, ForeignKey, Index, Integer, String, Text, Uuid, func, select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Mapped, Session, mapped_column, sessionmaker

from app.database import create_database_engine, normalize_database_url
from app.stores.rules import (
    MAX_ACTIVE_RULES,
    MAX_REASON_CHARS,
    MAX_TEXT_CHARS,
)
from app.stores.base import Base


class BoardRule(Base):
    __tablename__ = "board_rules"
    __table_args__ = (
        Index("ix_board_rules_status", "status"),
        Index("ix_board_rules_chat_session_id", "chat_session_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    chat_session_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(),
        ForeignKey("chat_sessions.id", ondelete="CASCADE"),
        nullable=False,
    )
    uid: Mapped[str] = mapped_column(String(36), unique=True, nullable=False)
    text: Mapped[str] = mapped_column(String(MAX_TEXT_CHARS), nullable=False)
    author: Mapped[str] = mapped_column(String(120), nullable=False)
    reason: Mapped[str] = mapped_column(String(MAX_REASON_CHARS), nullable=False, default="")
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    created_at: Mapped[float] = mapped_column(Float, nullable=False)
    archived_at: Mapped[float | None] = mapped_column(Float, nullable=True)


class BoardRuleState(Base):
    __tablename__ = "board_rule_state"

    chat_session_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(),
        ForeignKey("chat_sessions.id", ondelete="CASCADE"),
        primary_key=True,
    )
    key: Mapped[str] = mapped_column(String(40), primary_key=True, default="rules")
    epoch: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    agent_sync: Mapped[str] = mapped_column(Text, nullable=False, default="")


class SqlAlchemyRuleStore:
    def __init__(self, database_url: str | Engine):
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
        self._lock = threading.Lock()
        self._callbacks: list = []
        self._agent_sync: dict[str, int] = {}

    def on_change(self, callback):
        self._callbacks.append(callback)

    def _fire(self, action: str, rule: dict):
        for cb in self._callbacks:
            try:
                cb(action, rule)
            except Exception:
                pass

    def _state(self, session: Session, chat_session_id: str) -> BoardRuleState:
        state = session.get(BoardRuleState, (uuid.UUID(chat_session_id), "rules"))
        if state is None:
            state = BoardRuleState(
                chat_session_id=uuid.UUID(chat_session_id),
                key="rules",
                epoch=0,
                agent_sync="",
            )
            session.add(state)
            session.flush()
        return state

    def _bump_epoch(self, session: Session, chat_session_id: str) -> None:
        self._state(session, chat_session_id).epoch += 1

    def _get_rule(
        self,
        session: Session,
        chat_session_id: str,
        rule_id: int,
    ) -> BoardRule | None:
        return session.scalar(
            select(BoardRule).where(
                BoardRule.id == rule_id,
                BoardRule.chat_session_id == uuid.UUID(chat_session_id),
            )
        )

    def _rule_dict(self, rule: BoardRule) -> dict:
        data = {
            "id": rule.id,
            "uid": rule.uid,
            "text": rule.text,
            "author": rule.author,
            "reason": rule.reason,
            "status": rule.status,
            "created_at": rule.created_at,
        }
        if rule.archived_at is not None:
            data["archived_at"] = rule.archived_at
        return data

    def list_all(self, chat_session_id: str) -> list[dict]:
        with self._lock, self._sessions() as session:
            rules = session.scalars(
                select(BoardRule)
                .where(BoardRule.chat_session_id == uuid.UUID(chat_session_id))
                .order_by(BoardRule.id)
            ).all()
            return [self._rule_dict(rule) for rule in rules]

    def get(self, chat_session_id: str, rule_id: int) -> dict | None:
        with self._lock, self._sessions() as session:
            rule = self._get_rule(session, chat_session_id, rule_id)
            return self._rule_dict(rule) if rule else None

    def active_list(self, chat_session_id: str) -> dict:
        with self._lock, self._sessions() as session:
            state = self._state(session, chat_session_id)
            rules = session.scalars(
                select(BoardRule)
                .where(
                    BoardRule.chat_session_id == uuid.UUID(chat_session_id),
                    BoardRule.status == "active",
                )
                .order_by(BoardRule.id)
            ).all()
            return {"epoch": state.epoch, "rules": [rule.text for rule in rules]}

    def epoch(self, chat_session_id: str) -> int:
        with self._lock, self._sessions() as session:
            return self._state(session, chat_session_id).epoch

    def propose(
        self,
        chat_session_id: str,
        text: str,
        author: str,
        reason: str = "",
    ) -> dict | None:
        with self._lock, self._sessions() as session:
            total = session.scalar(
                select(func.count())
                .select_from(BoardRule)
                .where(BoardRule.chat_session_id == uuid.UUID(chat_session_id))
            )
            if int(total or 0) >= 50:
                return None
            rule = BoardRule(
                chat_session_id=uuid.UUID(chat_session_id),
                uid=str(uuid.uuid4()),
                text=text.strip()[:MAX_TEXT_CHARS],
                author=author.strip(),
                reason=reason.strip()[:MAX_REASON_CHARS],
                status="pending",
                created_at=time.time(),
            )
            session.add(rule)
            session.commit()
            result = self._rule_dict(rule)
        self._fire("propose", result)
        return result

    def activate(self, chat_session_id: str, rule_id: int) -> dict | None:
        with self._lock, self._sessions() as session:
            active_count = session.scalar(
                select(func.count())
                .select_from(BoardRule)
                .where(
                    BoardRule.chat_session_id == uuid.UUID(chat_session_id),
                    BoardRule.status == "active",
                )
            )
            if int(active_count or 0) >= MAX_ACTIVE_RULES:
                return None
            rule = self._get_rule(session, chat_session_id, rule_id)
            if rule is None:
                return None
            rule.status = "active"
            self._bump_epoch(session, chat_session_id)
            session.commit()
            result = self._rule_dict(rule)
        self._fire("activate", result)
        return result

    def make_draft(self, chat_session_id: str, rule_id: int) -> dict | None:
        with self._lock, self._sessions() as session:
            rule = self._get_rule(session, chat_session_id, rule_id)
            if rule is None:
                return None
            was_active = rule.status == "active"
            rule.status = "draft"
            rule.archived_at = None
            if was_active:
                self._bump_epoch(session, chat_session_id)
            session.commit()
            result = self._rule_dict(rule)
        self._fire("edit", result)
        return result

    def deactivate(self, chat_session_id: str, rule_id: int) -> dict | None:
        with self._lock, self._sessions() as session:
            rule = self._get_rule(session, chat_session_id, rule_id)
            if rule is None or rule.status not in ("active", "proposed", "draft", "pending"):
                return None
            was_active = rule.status == "active"
            rule.status = "archived"
            rule.archived_at = time.time()
            if was_active:
                self._bump_epoch(session, chat_session_id)
            session.commit()
            result = self._rule_dict(rule)
        self._fire("deactivate", result)
        return result

    def edit(
        self,
        chat_session_id: str,
        rule_id: int,
        text: str | None = None,
        reason: str | None = None,
    ) -> dict | None:
        with self._lock, self._sessions() as session:
            rule = self._get_rule(session, chat_session_id, rule_id)
            if rule is None:
                return None
            was_active = rule.status == "active"
            if text is not None:
                rule.text = text.strip()[:MAX_TEXT_CHARS]
            if reason is not None:
                rule.reason = reason.strip()[:MAX_REASON_CHARS]
            if was_active:
                self._bump_epoch(session, chat_session_id)
            session.commit()
            result = self._rule_dict(rule)
        self._fire("edit", result)
        return result

    def delete(self, chat_session_id: str, rule_id: int) -> dict | None:
        with self._lock, self._sessions() as session:
            rule = self._get_rule(session, chat_session_id, rule_id)
            if rule is None:
                return None
            was_active = rule.status == "active"
            result = self._rule_dict(rule)
            session.delete(rule)
            if was_active:
                self._bump_epoch(session, chat_session_id)
            session.commit()
        self._fire("delete", result)
        return result

    def set_remind(self, chat_session_id: str):
        with self._lock, self._sessions() as session:
            self._bump_epoch(session, chat_session_id)
            session.commit()

    def clear_remind(self):
        pass

    def report_agent_sync(self, agent_name: str, epoch: int):
        with self._lock:
            self._agent_sync[agent_name] = epoch

    def agent_freshness(self, chat_session_id: str) -> dict:
        with self._lock, self._sessions() as session:
            current = self._state(session, chat_session_id).epoch
            result = {}
            for name, last_epoch in self._agent_sync.items():
                status = "fresh" if last_epoch >= current else "stale"
                result[name] = {"last_epoch": last_epoch, "status": status}
            return {"epoch": current, "agents": result}

    def count_active(self, chat_session_id: str) -> int:
        with self._lock, self._sessions() as session:
            return int(
                session.scalar(
                    select(func.count())
                    .select_from(BoardRule)
                    .where(
                        BoardRule.chat_session_id == uuid.UUID(chat_session_id),
                        BoardRule.status == "active",
                    )
                )
                or 0
            )

    def count_draft(self, chat_session_id: str) -> int:
        with self._lock, self._sessions() as session:
            return int(
                session.scalar(
                    select(func.count())
                    .select_from(BoardRule)
                    .where(
                        BoardRule.chat_session_id == uuid.UUID(chat_session_id),
                        BoardRule.status == "draft",
                    )
                )
                or 0
            )

    def count_proposed(self, chat_session_id: str) -> int:
        with self._lock, self._sessions() as session:
            return int(
                session.scalar(
                    select(func.count())
                    .select_from(BoardRule)
                    .where(
                        BoardRule.chat_session_id == uuid.UUID(chat_session_id),
                        BoardRule.status.in_(("pending", "proposed")),
                    )
                )
                or 0
            )

    def set_import_metadata(
        self,
        chat_session_id: str,
        rule_id: int,
        *,
        uid: str | None = None,
        archived_at: float | None = None,
    ) -> None:
        with self._lock, self._sessions() as session:
            rule = self._get_rule(session, chat_session_id, rule_id)
            if rule is None:
                return
            if uid:
                rule.uid = uid
            if archived_at is not None and rule.status == "archived":
                rule.archived_at = archived_at
            session.commit()
