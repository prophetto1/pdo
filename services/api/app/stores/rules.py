"""Rules store — shared working style for agents. Agents propose, humans approve."""

import json
import time
import threading
import uuid
from pathlib import Path

from app.session_scope import LEGACY_GLOBAL_CHAT_SESSION_ID

MAX_ACTIVE_RULES = 10
MAX_TEXT_CHARS = 160
MAX_REASON_CHARS = 240
SOFT_WARNING_THRESHOLD = 7


def _rule_belongs(rule: dict, chat_session_id: str) -> bool:
    return rule.get("chat_session_id") == chat_session_id


class RuleStore:
    def __init__(self, path: str):
        self._path = Path(path)
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._rules: list[dict] = []
        self._next_id = 1
        self._epochs: dict[str, int] = {}
        self._agent_sync: dict[str, int] = {}  # agent_name -> last_epoch_seen
        self._lock = threading.Lock()
        self._callbacks: list = []
        self._load()

    def _load(self):
        if not self._path.exists():
            return
        try:
            raw = json.loads(self._path.read_text("utf-8"))
            if isinstance(raw, dict):
                self._rules = raw.get("rules", [])
                legacy_epoch = raw.get("epoch", 0)
                if legacy_epoch:
                    self._epochs[LEGACY_GLOBAL_CHAT_SESSION_ID] = int(legacy_epoch)
            elif isinstance(raw, list):
                self._rules = raw
                self._migrate_legacy()
                self._epochs[LEGACY_GLOBAL_CHAT_SESSION_ID] = 1
            migrated = False
            for rule in self._rules:
                if not rule.get("chat_session_id"):
                    rule["chat_session_id"] = LEGACY_GLOBAL_CHAT_SESSION_ID
                    migrated = True
            if self._rules:
                self._next_id = max(d["id"] for d in self._rules) + 1
            if migrated:
                self._save()
        except (json.JSONDecodeError, KeyError):
            self._rules = []

    def _migrate_legacy(self):
        """Migrate legacy decision format to rules format."""
        for r in self._rules:
            if "decision" in r and "text" not in r:
                r["text"] = r.pop("decision")
            if r.get("status") == "approved":
                r["status"] = "active"
            elif r.get("status") == "proposed":
                r["status"] = "draft"
            if "owner" in r and "author" not in r:
                r["author"] = r.pop("owner")
            elif "author" not in r:
                r["author"] = r.get("owner", "user")

    def _save(self):
        data = {
            "epochs": self._epochs,
            "rules": self._rules,
        }
        self._path.write_text(
            json.dumps(data, indent=2, ensure_ascii=False) + "\n",
            "utf-8",
        )

    def on_change(self, callback):
        """Register a callback(action, rule) fired on any change."""
        self._callbacks.append(callback)

    def _fire(self, action: str, rule: dict):
        for cb in self._callbacks:
            try:
                cb(action, rule)
            except Exception:
                pass

    def _bump_epoch(self, chat_session_id: str):
        self._epochs[chat_session_id] = self.epoch(chat_session_id) + 1

    def epoch(self, chat_session_id: str) -> int:
        return int(self._epochs.get(chat_session_id, 0))

    def list_all(self, chat_session_id: str) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self._rules if _rule_belongs(r, chat_session_id)]

    def get(self, chat_session_id: str, rule_id: int) -> dict | None:
        with self._lock:
            for r in self._rules:
                if r["id"] == rule_id and _rule_belongs(r, chat_session_id):
                    return dict(r)
            return None

    def active_list(self, chat_session_id: str) -> dict:
        with self._lock:
            active_rules = [
                r["text"] for r in self._rules
                if _rule_belongs(r, chat_session_id) and r.get("status") == "active"
            ]
            return {
                "epoch": self.epoch(chat_session_id),
                "rules": active_rules,
            }

    def propose(self, chat_session_id: str, text: str, author: str, reason: str = "") -> dict | None:
        with self._lock:
            scoped = [r for r in self._rules if _rule_belongs(r, chat_session_id)]
            if len(scoped) >= 50:
                return None
            r = {
                "id": self._next_id,
                "uid": str(uuid.uuid4()),
                "chat_session_id": chat_session_id,
                "text": text.strip()[:MAX_TEXT_CHARS],
                "author": author.strip(),
                "reason": reason.strip()[:MAX_REASON_CHARS],
                "status": "pending",
                "created_at": time.time(),
            }
            self._next_id += 1
            self._rules.append(r)
            self._save()
        self._fire("propose", r)
        return r

    def activate(self, chat_session_id: str, rule_id: int) -> dict | None:
        with self._lock:
            active_count = sum(
                1 for r in self._rules
                if _rule_belongs(r, chat_session_id) and r.get("status") == "active"
            )
            if active_count >= MAX_ACTIVE_RULES:
                return None
            for r in self._rules:
                if r["id"] == rule_id and _rule_belongs(r, chat_session_id):
                    r["status"] = "active"
                    self._bump_epoch(chat_session_id)
                    self._save()
                    result = dict(r)
                    break
            else:
                return None
        self._fire("activate", result)
        return result

    def make_draft(self, chat_session_id: str, rule_id: int) -> dict | None:
        with self._lock:
            for r in self._rules:
                if r["id"] == rule_id and _rule_belongs(r, chat_session_id):
                    was_active = r.get("status") == "active"
                    r["status"] = "draft"
                    r.pop("archived_at", None)
                    if was_active:
                        self._bump_epoch(chat_session_id)
                    self._save()
                    result = dict(r)
                    break
            else:
                return None
        self._fire("edit", result)
        return result

    def deactivate(self, chat_session_id: str, rule_id: int) -> dict | None:
        with self._lock:
            for r in self._rules:
                if (
                    r["id"] == rule_id
                    and _rule_belongs(r, chat_session_id)
                    and r.get("status") in ("active", "proposed", "draft")
                ):
                    was_active = r.get("status") == "active"
                    r["status"] = "archived"
                    r["archived_at"] = time.time()
                    if was_active:
                        self._bump_epoch(chat_session_id)
                    self._save()
                    result = dict(r)
                    break
            else:
                return None
        self._fire("deactivate", result)
        return result

    def edit(
        self,
        chat_session_id: str,
        rule_id: int,
        text: str | None = None,
        reason: str | None = None,
    ) -> dict | None:
        with self._lock:
            for r in self._rules:
                if r["id"] == rule_id and _rule_belongs(r, chat_session_id):
                    was_active = r.get("status") == "active"
                    if text is not None:
                        r["text"] = text.strip()[:MAX_TEXT_CHARS]
                    if reason is not None:
                        r["reason"] = reason.strip()[:MAX_REASON_CHARS]
                    if was_active:
                        self._bump_epoch(chat_session_id)
                    self._save()
                    result = dict(r)
                    break
            else:
                return None
        self._fire("edit", result)
        return result

    def delete(self, chat_session_id: str, rule_id: int) -> dict | None:
        with self._lock:
            for i, r in enumerate(self._rules):
                if r["id"] == rule_id and _rule_belongs(r, chat_session_id):
                    was_active = r.get("status") == "active"
                    removed = self._rules.pop(i)
                    if was_active:
                        self._bump_epoch(chat_session_id)
                    self._save()
                    result = dict(removed)
                    break
            else:
                return None
        self._fire("delete", result)
        return result

    def set_remind(self, chat_session_id: str):
        with self._lock:
            self._bump_epoch(chat_session_id)
            self._save()

    def clear_remind(self):
        pass

    def report_agent_sync(self, agent_name: str, epoch: int):
        with self._lock:
            self._agent_sync[agent_name] = epoch

    def agent_freshness(self, chat_session_id: str) -> dict:
        with self._lock:
            current = self.epoch(chat_session_id)
            result = {}
            for name, last_epoch in self._agent_sync.items():
                status = "fresh" if last_epoch >= current else "stale"
                result[name] = {"last_epoch": last_epoch, "status": status}
            return {"epoch": current, "agents": result}

    def count_active(self, chat_session_id: str) -> int:
        with self._lock:
            return sum(
                1 for r in self._rules
                if _rule_belongs(r, chat_session_id) and r.get("status") == "active"
            )

    def count_draft(self, chat_session_id: str) -> int:
        with self._lock:
            return sum(
                1 for r in self._rules
                if _rule_belongs(r, chat_session_id) and r.get("status") == "draft"
            )

    def count_proposed(self, chat_session_id: str) -> int:
        with self._lock:
            return sum(
                1 for r in self._rules
                if _rule_belongs(r, chat_session_id) and r.get("status") in ("pending", "proposed")
            )

    def export_all(self) -> list[dict]:
        """Export every rule across chat sessions (archive lane only)."""
        with self._lock:
            return [dict(r) for r in self._rules]
