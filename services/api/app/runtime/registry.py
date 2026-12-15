"""Runtime Registry — single source of truth for all live agent state.

Seeded from config.toml base definitions. All systems read from the registry
at runtime, never from config.toml directly.

Thread-safe: a single threading.Lock guards all mutations.
"""

import colorsys
import secrets
import threading
import time
import uuid
from dataclasses import dataclass, field


# Seat kinds: what process is allowed to sit in a room seat.
# Product rule: work seats are cli or bridge only — never ack under a production name
# when a real brain already holds the family.
WORK_SEAT_KINDS = frozenset({"cli", "bridge"})
KNOWN_SEAT_KINDS = frozenset({"cli", "bridge", "ack"})


@dataclass
class Instance:
    """A live agent instance."""
    name: str       # canonical ID: "gemini", "gemini-2"
    base: str       # base family: "gemini"
    slot: int       # 1, 2, 3...
    label: str      # "Gemini", "Gemini 2", or human-set custom
    color: str      # hex color (derived from base + slot)
    identity_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    token: str = field(default_factory=lambda: secrets.token_hex(16))
    epoch: int = 1
    state: str = "pending"   # "pending" | "active"
    registered_at: float = field(default_factory=time.time)
    last_seen_at: float = field(default_factory=time.time)
    kind: str = ""  # "cli" | "bridge" | "ack" | "" (legacy/unknown)
    # Board binding for governed room isolation (set at registration).
    organization_id: str = ""
    project_id: str = ""
    chat_session_id: str = ""
    actor_id: str = ""
    harness_profile_id: str = ""
    model_profile_id: str | None = None
    runtime_session_id: str = ""
    repository_public_id: str = ""
    provider_base: str = ""
    socket_connected: bool = False


class RuntimeRegistry:
    GRACE_PERIOD = 30  # seconds — name reserved after deregister

    def __init__(self, data_dir: str = "./data", runtime_state_store=None):
        self._lock = threading.Lock()
        self._governed_bases: set[str] = set()
        self._bases: dict[str, dict] = {}          # base name → config template
        self._instances: dict[str, Instance] = {}   # canonical name → Instance
        self._reserved: dict[str, float] = {}       # name → deregister timestamp
        self._renames: dict[str, str] = {}           # old name → new name (for heartbeat redirect)
        self._on_change_cbs: list = []
        self._runtime_state_store = runtime_state_store
        self._load_renames()

    # --- Setup ---

    def seed(self, agents_config: dict, *, governed: bool = False):
        """Load base templates from config.toml [agents.*] section."""
        with self._lock:
            for name, cfg in agents_config.items():
                self._bases[name] = dict(cfg)
                if governed:
                    self._governed_bases.add(name)

    def on_change(self, cb):
        """Register a callback fired after any registry mutation."""
        self._on_change_cbs.append(cb)

    def _notify(self):
        for cb in self._on_change_cbs:
            try:
                cb()
            except Exception:
                pass

    # --- Rename persistence ---

    def _load_renames(self):
        if self._runtime_state_store is None:
            return
        try:
            self._renames = self._runtime_state_store.all_renames()
        except Exception:
            self._renames = {}

    def _save_renames(self):
        """Persist rename cache to the DB runtime-state store."""
        if self._runtime_state_store is None:
            return
        with self._lock:
            data = dict(self._renames)
        for old_name, new_name in data.items():
            try:
                self._runtime_state_store.set_rename(old_name, new_name)
            except Exception:
                pass

    # --- Registration ---

    def register(
        self,
        base: str,
        label: str | None = None,
        *,
        singleton: bool = False,
        kind: str | None = None,
        organization_id: str | None = None,
        project_id: str | None = None,
        chat_session_id: str | None = None,
        actor_id: str | None = None,
        harness_profile_id: str | None = None,
        model_profile_id: str | None = None,
        runtime_session_id: str | None = None,
        repository_public_id: str | None = None,
        provider_base: str | None = None,
    ) -> dict | None:
        """Register a new instance of `base`. Returns slot info or None if unknown base.

        When a 2nd instance registers, slot 1 is renamed from 'base' to 'base-1'
        to prevent identity ambiguity. The rename info is returned as '_renamed_slot1'.

        singleton=True: reclaim the canonical base name, drop other family slots,
        clear grace reservations, rotate token. Prevents grok → grok-2 pile-up.

        kind: cli | bridge | ack — seat ownership model.
        - ACK cannot register (or reclaim) when a cli/bridge already holds the family.
        - CLI/bridge singleton reclaim may replace ACK smoke seats.
        Raises ValueError on seat conflicts (caller maps to HTTP 409).
        """
        with self._lock:
            if base not in self._bases:
                return None

            kind_n = _normalize_kind(kind)
            organization_n = str(organization_id or "")
            project_n = str(project_id or "")
            actor_n = str(actor_id or "")
            runtime_n = str(runtime_session_id or "")
            governed_scope = bool(organization_n and project_n and actor_n and runtime_n)
            if base in self._governed_bases and not governed_scope:
                raise ValueError(
                    f"governed actor base '{base}' requires exact runtime registration"
                )

            if governed_scope:
                # Names and harness families are not individual identity. Reject
                # before singleton cleanup can steal the holder's seat/token.
                holders = [
                    instance
                    for instance in self._instances.values()
                    if instance.organization_id == organization_n
                    and instance.actor_id == actor_n
                ]
                for holder in holders:
                    exact_reconnect = singleton and (
                        holder.runtime_session_id == runtime_n
                        and holder.base == base
                        and holder.project_id == project_n
                        and holder.chat_session_id == str(chat_session_id or "")
                        and holder.repository_public_id == str(repository_public_id or "")
                        and holder.harness_profile_id == str(harness_profile_id or "")
                        and holder.model_profile_id == model_profile_id
                        and holder.provider_base == str(provider_base or "")
                    )
                    if not exact_reconnect:
                        raise ValueError("actor already has an active runtime")

            # Product rule: never let ACK steal a work seat (cli/bridge).
            if kind_n == "ack":
                holders = [
                    i
                    for i in self._instances.values()
                    if i.base == base and i.kind in WORK_SEAT_KINDS
                ]
                if holders:
                    h = holders[0]
                    raise ValueError(
                        f"seat '{base}' held by {h.kind} ({h.name}); "
                        "ACK smoke worker cannot claim production name"
                    )
                # ACK must not singleton-reclaim over itself if a work kind is reserved
                # in grace either — only block live work holders (above).

            self._expire_reserved()
            base_cfg = self._bases[base]

            if singleton:
                # A governed reconnect replaces only this exact durable lease.
                # The organization/actor guard above preserves all other holders.
                # Legacy singleton families retain their existing behavior.
                for storage_key, instance in list(self._instances.items()):
                    same_singleton_scope = instance.base == base and (
                        not governed_scope
                        or (
                            instance.organization_id == organization_n
                            and instance.actor_id == actor_n
                            and instance.runtime_session_id == runtime_n
                        )
                    )
                    if same_singleton_scope:
                        del self._instances[storage_key]
                if not governed_scope:
                    # Drop grace reservations for this legacy family so slot 1 is free now.
                    for rn in [n for n in self._reserved if self._parse_name(n)[0] == base]:
                        del self._reserved[rn]
                    # Clear legacy rename crumbs pointing at this family.
                    for old, new in list(self._renames.items()):
                        if self._parse_name(old)[0] == base or self._parse_name(new)[0] == base:
                            del self._renames[old]

                lbl = label or base_cfg.get("label", base.capitalize())
                if kind_n == "ack" and not (label or "").strip():
                    lbl = f"smoke {base}"
                color = _derive_color(base_cfg.get("color", "#888"), 1)
                inst = Instance(
                    name=base,
                    base=base,
                    slot=1,
                    label=lbl,
                    color=color,
                    state="active",
                    kind=kind_n,
                    organization_id=organization_n,
                    project_id=project_n,
                    chat_session_id=str(chat_session_id or ""),
                    actor_id=actor_n,
                    harness_profile_id=str(harness_profile_id or ""),
                    model_profile_id=model_profile_id,
                    runtime_session_id=runtime_n,
                    repository_public_id=str(repository_public_id or ""),
                    provider_base=str(provider_base or ""),
                )
                self._instances[self._storage_key(inst)] = inst
                result = _inst_dict(inst, include_token=True)
                result["reclaimed"] = True
            else:
                # Find next free slot
                taken = {i.slot for i in self._instances.values() if i.base == base}
                reserved = set()
                for rn in self._reserved:
                    rb, rs = self._parse_name(rn)
                    if rb == base:
                        reserved.add(rs)

                slot = 1
                while slot in taken or slot in reserved:
                    slot += 1

                # When a 2nd instance registers, rename slot-1 from "base" to "base-1"
                # so that no instance shares a name with the base family.  This prevents
                # a second instance from sending messages as "base" (identity theft).
                renamed_slot1 = None
                if slot >= 2 and base in self._instances:
                    slot1 = self._instances[base]
                    if slot1.base == base and slot1.slot == 1:
                        new_s1_name = f"{base}-1"
                        del self._instances[base]
                        slot1.name = new_s1_name
                        slot1.label = f"{base_cfg.get('label', base.capitalize())} 1"
                        # Color stays the same (slot 1 = base color)
                        self._instances[new_s1_name] = slot1
                        self._renames[base] = new_s1_name
                        renamed_slot1 = {"old": base, "new": new_s1_name}

                name = base if slot == 1 else f"{base}-{slot}"
                color = _derive_color(base_cfg.get("color", "#888"), slot)

                if label:
                    lbl = label
                elif kind_n == "ack":
                    lbl = f"smoke {base}" if slot == 1 else f"smoke {base} {slot}"
                elif slot == 1:
                    lbl = base_cfg.get("label", base.capitalize())
                else:
                    lbl = f"{base_cfg.get('label', base.capitalize())} {slot}"

                # Fresh registrations are immediately authoritative. Identity
                # recovery/reclaim still uses chat_claim, but normal startup should
                # not block on a manual confirmation step.
                state = "active"
                inst = Instance(
                    name=name,
                    base=base,
                    slot=slot,
                    label=lbl,
                    color=color,
                    state=state,
                    kind=kind_n,
                    organization_id=str(organization_id or ""),
                    project_id=str(project_id or ""),
                    chat_session_id=str(chat_session_id or ""),
                    actor_id=str(actor_id or ""),
                    harness_profile_id=str(harness_profile_id or ""),
                    model_profile_id=model_profile_id,
                    runtime_session_id=str(runtime_session_id or ""),
                    repository_public_id=str(repository_public_id or ""),
                    provider_base=str(provider_base or ""),
                )
                self._instances[self._storage_key(inst)] = inst
                result = _inst_dict(inst, include_token=True)
                if renamed_slot1:
                    result["_renamed_slot1"] = renamed_slot1

        self._notify()
        self._save_renames()
        return result

    def deregister(
        self,
        name: str,
        *,
        organization_id: str | None = None,
        runtime_session_id: str | None = None,
    ) -> dict | None:
        """Remove an instance. Name is reserved for GRACE_PERIOD seconds.

        Returns result dict with 'ok' and optional '_renamed_back' info,
        or None if instance not found.
        """
        with self._lock:
            found = self._find_instance_entry(
                name,
                organization_id=organization_id,
                runtime_session_id=runtime_session_id,
            )
            if found is None:
                return None
            storage_key, removed = found
            base = removed.base
            del self._instances[storage_key]
            governed = bool(
                removed.organization_id
                and removed.project_id
                and removed.actor_id
                and removed.runtime_session_id
            )
            if not governed:
                self._reserved[name] = time.time()

            # If family drops to 1 instance with a numbered name, rename back to base
            renamed_back = None
            family = [
                i
                for i in self._instances.values()
                if i.base == base
                and not (
                    i.organization_id
                    and i.project_id
                    and i.actor_id
                    and i.runtime_session_id
                )
            ]
            if not governed and len(family) == 1:
                remaining = family[0]
                r_base, r_slot = self._parse_name(remaining.name)
                if r_base == base and remaining.name != base:
                    old_name = remaining.name
                    remaining_key = self._storage_key(remaining)
                    del self._instances[remaining_key]
                    remaining.name = base
                    remaining.slot = 1
                    base_cfg = self._bases.get(base, {})
                    remaining.label = base_cfg.get("label", base.capitalize())
                    remaining.color = _derive_color(base_cfg.get("color", "#888"), 1)
                    self._instances[self._storage_key(remaining)] = remaining
                    self._renames[old_name] = base
                    renamed_back = {"old": old_name, "new": base}

        self._notify()
        self._save_renames()
        result = {
            "ok": True,
            "runtime_session_id": removed.runtime_session_id,
            "actor_id": removed.actor_id,
            "harness_profile_id": removed.harness_profile_id,
            "model_profile_id": removed.model_profile_id,
            "repository_public_id": removed.repository_public_id,
            "provider_base": removed.provider_base,
            "organization_id": removed.organization_id,
            "project_id": removed.project_id,
            "chat_session_id": removed.chat_session_id,
        }
        if renamed_back:
            result["_renamed_back"] = renamed_back
        return result

    # --- Identity Claim ---

    def claim(self, sender: str, target_name: str | None = None) -> dict | str:
        """Claim an identity. Returns instance dict on success, error string on failure.

        Family-based matching: sender can be a base family name (e.g. 'claude')
        and the server assigns the next unclaimed instance of that family.

        - sender='claude', no target: assign first unclaimed claude instance
        - sender='claude', target='claude-music': assign unclaimed instance AND rename
        - sender='claude-2' (exact match): confirm that specific instance
        """
        error = None
        result = None
        with self._lock:
            inst = None

            # If sender is a base family name, use family-based matching
            # (don't exact-match the slot-1 instance — that causes both
            # callers to claim the same identity)
            if sender in self._bases:
                # Find first unclaimed (pending) instance in this family
                for candidate in self._instances.values():
                    if candidate.base == sender and candidate.state == "pending":
                        inst = candidate
                        break
                # If no pending, fall back to any instance in the family
                if not inst:
                    for candidate in self._instances.values():
                        if candidate.base == sender:
                            inst = candidate
                            break
            else:
                # Exact match for specific instance names (e.g. 'claude-2')
                inst = self._instances.get(sender)

            if not inst:
                error = f"No available {sender} instance. Is a wrapper registered?"
            elif target_name is None or target_name == inst.name:
                # Accept current name — but don't auto-activate pending instances.
                # Pending instances must be named by human (lightbox) or reclaimed
                # with an explicit target name (breadcrumb resume).
                if inst.state == "pending" and target_name is None:
                    result = _inst_dict(inst)  # return info but stay pending
                else:
                    inst.state = "active"
                    result = _inst_dict(inst)
            else:
                # Rename/reclaim — check collision and family guard
                if target_name in self._instances and target_name != inst.name:
                    error = f"Already claimed: {target_name}"
                elif (family_err := self._conflicts_with_other_family(target_name, inst.base)):
                    error = family_err
                else:
                    # Check slot collision within same family
                    t_base, t_slot = self._parse_name(target_name)
                    if t_base == inst.base:
                        slot_taken = any(
                            i.slot == t_slot and i.name != inst.name
                            for i in self._instances.values() if i.base == inst.base
                        )
                        if slot_taken:
                            error = f"Slot {t_slot} already occupied in {inst.base} family"
                    if not error:
                        # Swap identity to target name
                        self._reserved.pop(target_name, None)
                        old_name = inst.name
                        del self._instances[old_name]
                        inst.name = target_name
                        inst.state = "active"
                        # Recalculate slot, color, and label from target name
                        base_cfg = self._bases.get(inst.base, {})
                        if t_base == inst.base:
                            # Target parses as same family (e.g. 'claude' or 'claude-3')
                            inst.slot = t_slot
                            inst.color = _derive_color(base_cfg.get("color", "#888"), t_slot)
                            if t_slot == 1:
                                inst.label = base_cfg.get("label", inst.base.capitalize())
                            else:
                                inst.label = f"{base_cfg.get('label', inst.base.capitalize())} {t_slot}"
                        else:
                            # Custom name (e.g. 'claude-music') — keep slot color, use name as label
                            inst.label = target_name
                        self._instances[target_name] = inst
                        # Track rename so wrapper can discover it via heartbeat
                        self._renames[old_name] = target_name
                        result = _inst_dict(inst)

        if error:
            return error
        self._notify()
        self._save_renames()
        return result

    def confirm_pending(self, name: str) -> bool:
        """Auto-confirm a pending instance (10s timeout path)."""
        with self._lock:
            inst = self._instances.get(name)
            if not inst or inst.state != "pending":
                return False
            inst.state = "active"

        self._notify()
        self._save_renames()
        return True

    # --- Rename / Label ---

    def rename(self, old_name: str, new_name: str, label: str | None = None) -> dict | str:
        """Full identity rename (human-initiated). Returns instance dict or error string.

        Changes the sender ID, label, and tracks the rename for wrapper sync.
        If new_name == old_name, falls back to a label-only change.
        """
        with self._lock:
            inst = self._instances.get(old_name)
            if not inst:
                return f"Not found: {old_name}"

            if new_name == old_name:
                # Same identity — just update label
                if label:
                    inst.label = label
                result = _inst_dict(inst)
            elif new_name in self._instances:
                return f"Already taken: {new_name}"
            elif (family_err := self._conflicts_with_other_family(new_name, inst.base)):
                return family_err
            else:
                # Check slot collision within same family
                t_base, t_slot = self._parse_name(new_name)
                if t_base == inst.base:
                    slot_taken = any(
                        i.slot == t_slot and i.name != old_name
                        for i in self._instances.values() if i.base == inst.base
                    )
                    if slot_taken:
                        return f"Slot {t_slot} already occupied in {inst.base} family"

                # Move instance to new name
                del self._instances[old_name]
                inst.name = new_name

                # Set label (use provided label, or derive from new_name)
                base_cfg = self._bases.get(inst.base, {})
                if label:
                    inst.label = label
                elif t_base == inst.base and t_slot != inst.slot:
                    # Numbered variant (e.g. claude-3) — use "Claude 3"
                    if t_slot == 1:
                        inst.label = base_cfg.get("label", inst.base.capitalize())
                    else:
                        inst.label = f"{base_cfg.get('label', inst.base.capitalize())} {t_slot}"
                else:
                    inst.label = new_name

                # Update slot + color if it's a numbered family name
                if t_base == inst.base:
                    inst.slot = t_slot
                    inst.color = _derive_color(base_cfg.get("color", "#888"), t_slot)

                self._instances[new_name] = inst
                self._renames[old_name] = new_name
                result = _inst_dict(inst)

        self._notify()
        self._save_renames()
        return result

    def set_label(self, name: str, label: str) -> bool:
        """Set display label only (no identity change)."""
        with self._lock:
            inst = self._instances.get(name)
            if not inst:
                return False
            inst.label = label

        self._notify()
        self._save_renames()
        return True

    # --- Queries ---

    def get_instance(
        self,
        name: str,
        *,
        organization_id: str | None = None,
        runtime_session_id: str | None = None,
    ) -> dict | None:
        with self._lock:
            found = self._find_instance_entry(
                name,
                organization_id=organization_id,
                runtime_session_id=runtime_session_id,
            )
            return _inst_dict(found[1]) if found else None

    def get_all(
        self,
        *,
        organization_id: str | None = None,
        chat_session_id: str | None = None,
    ) -> dict[str, dict]:
        """All registered instances as {name: {name, base, slot, label, color, state}}."""
        with self._lock:
            selected = [
                instance
                for instance in self._instances.values()
                if (organization_id is None or instance.organization_id == str(organization_id))
                and (
                    chat_session_id is None
                    or instance.chat_session_id == str(chat_session_id)
                )
            ]
            return {instance.name: _inst_dict(instance) for instance in selected}

    def get_agent_config(self, *, chat_session_id: str | None = None) -> dict[str, dict]:
        """For WebSocket 'agents' message: {name: {color, label, base, state}}."""
        with self._lock:
            return {
                i.name: {"color": i.color, "label": i.label, "base": i.base, "state": i.state}
                for i in self._instances.values()
                if chat_session_id is None
                or i.chat_session_id == str(chat_session_id)
            }

    def get_all_names(self) -> list[str]:
        with self._lock:
            return list(dict.fromkeys(i.name for i in self._instances.values()))

    def get_active_names(self) -> list[str]:
        with self._lock:
            return list(
                dict.fromkeys(
                    i.name
                    for i in self._instances.values()
                    if i.state == "active"
                    and (not i.runtime_session_id or i.socket_connected)
                )
            )

    def get_instances_for(
        self,
        base: str,
        *,
        organization_id: str | None = None,
    ) -> list[dict]:
        with self._lock:
            return [
                _inst_dict(i)
                for i in self._instances.values()
                if i.base == base
                and (organization_id is None or i.organization_id == str(organization_id))
            ]

    def get_bases(self) -> dict[str, dict]:
        with self._lock:
            return dict(self._bases)

    def get_base_config(self, base: str) -> dict | None:
        with self._lock:
            return dict(self._bases[base]) if base in self._bases else None

    def is_agent_family(self, name: str) -> bool:
        """Check if a name belongs to any agent family (base, slot, or custom alias)."""
        with self._lock:
            # Check registered instance first (handles custom names like 'claude-music')
            inst = self._instances.get(name)
            if inst:
                return inst.base in self._bases
            # Fall back to name parsing for slot names like 'claude-2'
            base, _ = self._parse_name(name)
            if base in self._bases:
                return True
            # Treat unregistered custom aliases like 'claude-prime' as belonging
            # to the same family so stale senders are rejected until claimed.
            return any(name.startswith(f"{family}-") for family in self._bases)

    def family_instance_count(self, name: str) -> int:
        """Count registered instances in the same family as `name`."""
        with self._lock:
            # Check registered instance first (handles custom names)
            inst = self._instances.get(name)
            if inst:
                base = inst.base
            else:
                base, _ = self._parse_name(name)
                if base not in self._bases:
                    for family in self._bases:
                        if name.startswith(f"{family}-"):
                            base = family
                            break
            return sum(1 for i in self._instances.values() if i.base == base)

    def has_claimed_instances(self, base: str) -> bool:
        """Check if any instance in this family has been claimed (state=active)."""
        with self._lock:
            return any(
                i.state == "active" and i.base == base
                for i in self._instances.values()
            )

    def get_family_instance(self, base: str) -> dict | None:
        """Return the instance dict for a family if exactly one exists.
        Used by heartbeat to find renamed instances after server restart."""
        with self._lock:
            matches = [i for i in self._instances.values() if i.base == base]
            if len(matches) == 1:
                return _inst_dict(matches[0])
        return None

    def resolve_to_instances(self, name: str) -> list[str]:
        """Resolve a name to actual registered instance names.

        If `name` is a registered instance, returns [name].
        If `name` is a base family name with no exact match, returns all
        active instances in that family (e.g. 'claude' → ['claude-prime']).
        Otherwise returns [name] unchanged (for non-agent names like 'ben').
        """
        with self._lock:
            if any(instance.name == name for instance in self._instances.values()):
                return [name]
            # Check if it's a base name with registered family members
            if name in self._bases:
                members = [i.name for i in self._instances.values()
                           if i.base == name and i.state == "active"]
                if members:
                    return members
            return [name]

    def resolve_name(self, name: str) -> str:
        """Follow rename chain to find current canonical name."""
        with self._lock:
            # Follow renames (e.g. claude-2 → claude-music)
            seen = set()
            current = name
            while current in self._renames and current not in seen:
                seen.add(current)
                current = self._renames[current]
            return current

    def is_registered(
        self,
        name: str,
        *,
        organization_id: str | None = None,
        runtime_session_id: str | None = None,
    ) -> bool:
        with self._lock:
            if organization_id is None and runtime_session_id is None:
                return any(
                    instance.name == name for instance in self._instances.values()
                )
            return self._find_instance_entry(
                name,
                organization_id=organization_id,
                runtime_session_id=runtime_session_id,
            ) is not None

    def is_pending(self, name: str) -> bool:
        with self._lock:
            i = self._instances.get(name)
            return i is not None and i.state == "pending"

    def resolve_token(self, token: str) -> dict | None:
        """Map an instance_token to the current canonical instance dict, or None."""
        with self._lock:
            for inst in self._instances.values():
                if inst.token == token:
                    return _inst_dict(inst)
        return None

    def bind_board_scope(
        self,
        name: str,
        *,
        organization_id: str | None,
        project_id: str | None,
        chat_session_id: str | None,
        runtime_session_id: str | None = None,
    ) -> bool:
        """Attach exact board scope to a governed live instance."""
        organization = str(organization_id or "").strip()
        project = str(project_id or "").strip()
        sid = str(chat_session_id or "").strip()
        if not organization or not project or not sid:
            return False
        with self._lock:
            found = self._find_instance_entry(
                name,
                organization_id=organization if runtime_session_id else None,
                runtime_session_id=runtime_session_id,
            )
            if found is None:
                return False
            inst = found[1]
            inst.organization_id = organization
            inst.project_id = project
            inst.chat_session_id = sid
        return True

    def touch_presence(
        self,
        name: str,
        *,
        organization_id: str | None = None,
        runtime_session_id: str | None = None,
    ) -> bool:
        """Refresh one exact live seat without touching a same-name seat elsewhere."""
        with self._lock:
            found = self._find_instance_entry(
                name,
                organization_id=organization_id,
                runtime_session_id=runtime_session_id,
            )
            if found is None:
                return False
            if found[1].runtime_session_id and not found[1].socket_connected:
                return False
            found[1].last_seen_at = time.time()
            return True

    def set_socket_connected(
        self,
        name: str,
        *,
        connected: bool,
        organization_id: str,
        runtime_session_id: str,
    ) -> bool:
        with self._lock:
            found = self._find_instance_entry(
                name,
                organization_id=organization_id,
                runtime_session_id=runtime_session_id,
            )
            if found is None:
                return False
            found[1].socket_connected = bool(connected)
            found[1].last_seen_at = time.time()
        self._notify()
        return True

    def is_instance_online(
        self,
        instance: dict,
        *,
        timeout_seconds: float,
    ) -> bool:
        """Return scoped liveness for a registry instance snapshot."""
        name = str(instance.get("name") or "")
        organization_id = str(instance.get("organization_id") or "") or None
        runtime_session_id = str(instance.get("runtime_session_id") or "") or None
        with self._lock:
            found = self._find_instance_entry(
                name,
                organization_id=organization_id,
                runtime_session_id=runtime_session_id,
            )
            return bool(
                found
                and (not found[1].runtime_session_id or found[1].socket_connected)
                and time.time() - found[1].last_seen_at < float(timeout_seconds)
            )

    def get_pending(self) -> list[dict]:
        """All pending instances (for timeout checks)."""
        with self._lock:
            return [_inst_dict(i) for i in self._instances.values()
                    if i.state == "pending"]

    # --- Internal ---

    @staticmethod
    def _storage_key(instance: Instance) -> str:
        if (
            instance.organization_id
            and instance.project_id
            and instance.actor_id
            and instance.runtime_session_id
        ):
            return f"governed:{instance.runtime_session_id}"
        return instance.name

    def _find_instance_entry(
        self,
        name: str,
        *,
        organization_id: str | None = None,
        runtime_session_id: str | None = None,
    ) -> tuple[str, Instance] | None:
        """Find one seat under the caller-held lock; ambiguous names fail closed."""
        workspace_n = str(organization_id or "")
        runtime_n = str(runtime_session_id or "")
        matches = [
            (storage_key, instance)
            for storage_key, instance in self._instances.items()
            if instance.name == name
            and (not workspace_n or instance.organization_id == workspace_n)
            and (not runtime_n or instance.runtime_session_id == runtime_n)
        ]
        if len(matches) == 1:
            return matches[0]
        return None

    def _conflicts_with_other_family(self, name: str, own_base: str) -> str | None:
        """Check if `name` stomps on another family's namespace.

        Returns an error string if it conflicts, None if safe.
        Blocks: renaming claude to 'gemini', 'gemini-2', 'codex', etc.
        Allows: renaming claude to 'cudders', 'claude-prime', etc.
        """
        t_base, _ = self._parse_name(name)
        # If the parsed base matches a known family that isn't ours, block it
        if t_base in self._bases and t_base != own_base:
            return f"Name '{name}' conflicts with the {t_base} agent family"
        # Also block if the raw name exactly matches another family's base
        if name in self._bases and name != own_base:
            return f"Name '{name}' is a reserved agent family name"
        return None

    def _parse_name(self, name: str) -> tuple[str, int]:
        """Parse 'gemini-2' -> ('gemini', 2), 'gemini' -> ('gemini', 1)."""
        if "-" in name:
            prefix, suffix = name.rsplit("-", 1)
            try:
                return prefix, int(suffix)
            except ValueError:
                pass
        return name, 1

    def clean_renames_for(self, name: str):
        """Remove all rename chain entries pointing to or from `name`."""
        with self._lock:
            # Remove entries where name is a key (old name → ...)
            self._renames.pop(name, None)
            # Remove entries where name is a value (... → name)
            stale = [k for k, v in self._renames.items() if v == name]
            for k in stale:
                del self._renames[k]
        self._save_renames()

    def _expire_reserved(self):
        """Remove expired reservations. Must hold lock."""
        now = time.time()
        self._reserved = {n: t for n, t in self._reserved.items()
                          if now - t < self.GRACE_PERIOD}


# --- Module-level helpers ---

def _normalize_kind(kind: str | None) -> str:
    """Map register body / client aliases → cli | bridge | ack | ''."""
    raw = (kind or "").strip().casefold()
    aliases = {
        "cli": "cli",
        "wrapper": "cli",
        "cli-agent": "cli",
        "real": "cli",
        "bridge": "bridge",
        "session-bridge": "bridge",
        "ide": "bridge",
        "ack": "ack",
        "worker": "ack",
        "smoke": "ack",
        "pdo-agent-worker": "ack",
    }
    if not raw:
        return ""
    return aliases.get(raw, raw if raw in KNOWN_SEAT_KINDS else "")


def _inst_dict(inst: Instance, include_token: bool = False) -> dict:
    d = {
        "identity_id": inst.identity_id,
        "name": inst.name, "base": inst.base, "slot": inst.slot,
        "label": inst.label, "color": inst.color, "state": inst.state,
        "epoch": inst.epoch,
        "registered_at": inst.registered_at,
        "kind": inst.kind or "",
        "organization_id": inst.organization_id or "",
        "project_id": inst.project_id or "",
        "chat_session_id": inst.chat_session_id or "",
        "actor_id": inst.actor_id or "",
        "harness_profile_id": inst.harness_profile_id or "",
        "model_profile_id": inst.model_profile_id,
        "runtime_session_id": inst.runtime_session_id or "",
        "repository_public_id": inst.repository_public_id or "",
        "provider_base": inst.provider_base or "",
        "socket_connected": inst.socket_connected,
    }
    if include_token:
        d["token"] = inst.token
    return d


def _derive_color(base_hex: str, slot: int) -> str:
    """Derive variant color: slot 1 = base, slot N = hue/lightness shifted.

    Pattern: slot 2 = hue +25 deg, L +5%; slot 3 = hue -25 deg, L -5%; etc.
    """
    if slot == 1:
        return base_hex
    hx = base_hex.lstrip("#")
    if len(hx) != 6:
        return base_hex
    r, g, b = int(hx[0:2], 16), int(hx[2:4], 16), int(hx[4:6], 16)
    hue, lightness, saturation = colorsys.rgb_to_hls(r / 255, g / 255, b / 255)

    # Alternating hue shifts with increasing magnitude
    magnitude = ((slot - 1 + 1) // 2) * 25
    direction = 1 if slot % 2 == 0 else -1
    hue = (hue + direction * magnitude / 360) % 1.0
    lightness = max(0.15, min(0.85, lightness + direction * 0.05))

    r2, g2, b2 = colorsys.hls_to_rgb(hue, lightness, saturation)
    return f"#{int(r2 * 255):02x}{int(g2 * 255):02x}{int(b2 * 255):02x}"
