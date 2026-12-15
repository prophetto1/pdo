"""Message routing based on @mentions with per-channel loop guard."""

import re
from dataclasses import dataclass

from app.schemas.chat_submissions import SubmissionError
import warnings


@dataclass(frozen=True)
class HumanRoutingSnapshot:
    default_mention: str
    recognized_aliases: frozenset[str]
    online_actor_ids: frozenset[str]


def classify_ordinary_input(text: str) -> str:
    stripped = re.sub(r"@[\w-]+\s*", "", text).strip().lower()
    word = stripped.split()[0] if stripped else ""
    return "command" if word in {"/clear", "/continue", "/hatmaking", "/artchallenge", "/roastreview", "/poetry"} else "ordinary"


class Router:
    def __init__(self, agent_names: list[str], default_mention: str = "all",
                 max_hops: int = 4, online_checker=None):
        self.agent_names = set(n.lower() for n in agent_names)
        self.default_mention = self._normalize_default_mention(default_mention)
        self.max_hops = max_hops
        self._online_checker = online_checker  # callable() -> set of online agent names
        # Per-channel state: { channel: { hop_count, paused, guard_emitted } }
        self._channels: dict[str, dict] = {}
        self._build_pattern()

    def plan_human_targets(self, text: str, *, snapshot: HumanRoutingSnapshot,
                           eligible_aliases: dict[str, tuple[str, ...]]) -> list[str]:
        """No role inference, global alias expansion or hop mutation."""
        aliases = {key.casefold(): value for key, value in eligible_aliases.items()}
        recognized = {a.casefold() for a in snapshot.recognized_aliases} | set(aliases)
        mentions = {m.group(1).casefold() for m in re.finditer(r"@([\w-]+)(?![\w-])", text)}
        explicit = mentions & (recognized | {"all", "both"})
        targets: set[str] = set()
        def exact(alias):
            choices = aliases.get(alias, ())
            if len(choices) != 1:
                raise SubmissionError("message.recipient_unavailable")
            targets.add(choices[0])
        if explicit:
            for alias in sorted(explicit):
                if alias in {"all", "both"}:
                    targets.update(a for values in aliases.values() for a in values
                                   if a in snapshot.online_actor_ids)
                else:
                    exact(alias)
        else:
            default = snapshot.default_mention.casefold()
            if default in {"all", "both"}:
                targets.update(a for values in aliases.values() for a in values)
            elif default != "none":
                exact(default)
        return sorted(targets)

    def commit_human_turn(self, channel: str, chat_session_id: str) -> None:
        self._channels[self._route_key(channel, chat_session_id)] = {
            "hop_count": 0, "paused": False, "guard_emitted": False,
        }

    def _normalize_default_mention(self, default_mention: str) -> str:
        mention = (default_mention or "none").strip().lower()
        if mention == "both":
            warnings.warn(
                "default_mention='both' is deprecated; use 'all' instead.",
                DeprecationWarning,
                stacklevel=3,
            )
            return "all"
        return mention

    def set_default_mention(self, default_mention: str):
        """Update how unmentioned human messages are routed."""
        self.default_mention = self._normalize_default_mention(default_mention)

    def _route_key(self, channel: str, chat_session_id: str) -> str:
        return f"{chat_session_id}:{channel}"

    def _get_ch(self, channel: str, chat_session_id: str) -> dict:
        key = self._route_key(channel, chat_session_id)
        if key not in self._channels:
            self._channels[key] = {
                "hop_count": 0,
                "paused": False,
                "guard_emitted": False,
            }
        return self._channels[key]

    def _build_pattern(self):
        # Sort longest-first so "gemini-2" is tried before "gemini".
        # Also allow base-N instance forms (grok-2) even when only base "grok"
        # is known — multi-instance rooms pin sticky @grok-2 while offline.
        names = sorted(self.agent_names, key=len, reverse=True)
        parts: list[str] = []
        for n in names:
            esc = re.escape(n)
            if re.search(r"-\d+$", n):
                parts.append(esc)
            else:
                parts.append(rf"{esc}(?:-\d+)?")
        alternatives = "|".join(parts + ["both", "all"]) if parts else "both|all"
        self._mention_re = re.compile(
            rf"@({alternatives})(?![\w-])", re.IGNORECASE
        )

    def parse_mentions(self, text: str) -> list[str]:
        mentions = set()
        for match in self._mention_re.finditer(text):
            name = match.group(1).lower()
            if name in ("both", "all"):
                # Only tag online agents when using @all
                if self._online_checker:
                    online = self._online_checker()
                    mentions.update(n for n in self.agent_names if n in online)
                else:
                    mentions.update(self.agent_names)
            else:
                mentions.add(name)
        return list(mentions)

    def _is_agent(self, sender: str) -> bool:
        return sender.lower() in self.agent_names

    def _default_targets(self) -> list[str]:
        if self.default_mention == "all":
            return list(self.agent_names)
        if self.default_mention == "none":
            return []
        if self.default_mention in self.agent_names:
            return [self.default_mention]
        return []

    def get_targets(
        self,
        sender: str,
        text: str,
        channel: str = "general",
        chat_session_id: str | None = None,
    ) -> list[str]:
        """Determine which agents should receive this message."""
        from app.session_scope import routing_chat_session_id

        ch = self._get_ch(channel, chat_session_id or routing_chat_session_id())
        mentions = self.parse_mentions(text)

        if not self._is_agent(sender):
            # Human message resets hop counter and unpauses
            ch["hop_count"] = 0
            ch["paused"] = False
            ch["guard_emitted"] = False
            if not mentions:
                return self._default_targets()
            return mentions
        else:
            # Agent message: blocked while loop guard is active
            if ch["paused"]:
                return []
            # Only route if explicit @mention
            if not mentions:
                return []
            # Presence / control acks should not burn hop budget.
            stripped = (text or "").strip()
            if stripped.startswith("Ack from ") or stripped.startswith("Ack -") or stripped.startswith("Ack —"):
                return []
            ch["hop_count"] += 1
            if ch["hop_count"] > self.max_hops:
                ch["paused"] = True
                return []
            # Don't route back to self
            return [m for m in mentions if m != sender]

    def continue_routing(self, channel: str = "general", chat_session_id: str | None = None):
        """Resume after loop guard pause.

        If chat_session_id is given, clear that board's pause. Always also clear
        any other paused keys for the same channel so a mismatched scope id
        cannot leave the room stuck (common after HTTP agent + browser hops).
        """
        from app.session_scope import routing_chat_session_id

        if chat_session_id:
            ch = self._get_ch(channel, chat_session_id)
            ch["hop_count"] = 0
            ch["paused"] = False
            ch["guard_emitted"] = False
        else:
            fallback = routing_chat_session_id()
            if fallback:
                ch = self._get_ch(channel, fallback)
                ch["hop_count"] = 0
                ch["paused"] = False
                ch["guard_emitted"] = False

        suffix = f":{channel}"
        for key, state in self._channels.items():
            if key.endswith(suffix) and state.get("paused"):
                state["hop_count"] = 0
                state["paused"] = False
                state["guard_emitted"] = False

    def is_paused(self, channel: str = "general", chat_session_id: str | None = None) -> bool:
        from app.session_scope import routing_chat_session_id

        return self._get_ch(channel, chat_session_id or routing_chat_session_id())["paused"]

    def is_paused_any(self, channel: str) -> bool:
        suffix = f":{channel}"
        return any(
            state["paused"]
            for key, state in self._channels.items()
            if key.endswith(suffix)
        )

    def is_guard_emitted(self, channel: str = "general", chat_session_id: str | None = None) -> bool:
        from app.session_scope import routing_chat_session_id

        return self._get_ch(channel, chat_session_id or routing_chat_session_id())["guard_emitted"]

    def set_guard_emitted(self, channel: str = "general", chat_session_id: str | None = None):
        from app.session_scope import routing_chat_session_id

        self._get_ch(channel, chat_session_id or routing_chat_session_id())["guard_emitted"] = True

    def update_agents(self, names: list[str]):
        """Replace the agent name set and rebuild the mention regex."""
        self.agent_names = set(n.lower() for n in names)
        self._build_pattern()
