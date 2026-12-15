# SPDX-License-Identifier: MIT
# Brought from Nous Research hermes-agent
# commit 4f675cf2fc1dede6a6f951f682c3232f41c4efb7 blob 066341876ad12796fcbda81eaf159ad54f0c80e1
# original path: tools/focus_pane_tool.py
# Landed in PDO director package. Internal imports rewritten to app.director.*

#!/usr/bin/env python3
"""Reveal/focus a pane in the PDO desktop GUI.

Lives in the ``desktop_ui`` toolset (like the other GUI affordances), which the
GUI gateway enables only for desktop-sourced sessions. Emits ``pane.reveal``
through the shared ``desktop_ui`` bridge; the renderer runs each pane's own
reveal path and only acts on the active window (a background turn never moves
the user's focus). To show a URL/file, use ``open_preview``.
"""

import json

from app.director.tools import desktop_ui
from app.director.tools.registry import registry, tool_error

PANES = ("chat", "files", "terminal", "review", "sessions")


def focus_pane_tool(pane: str) -> str:
    """Ask the desktop GUI to reveal and focus ``pane``."""
    name = (pane or "").strip().lower()
    if name not in PANES:
        return tool_error(f"pane must be one of: {', '.join(PANES)}.")

    try:
        ok = desktop_ui.emit("pane.reveal", {"pane": name})
    except Exception as exc:
        return tool_error(f"Failed to focus the {name} pane: {exc}")
    if not ok:
        return tool_error("Pane focus is only available in the PDO desktop app.")

    return json.dumps({"success": True, "pane": name}, ensure_ascii=False)


FOCUS_PANE_SCHEMA = {
    "name": "focus_pane",
    "description": (
        "Reveal and focus a pane in the PDO desktop app when the user asks to "
        "see it — e.g. \"show me the terminal\", \"open the file browser\", \"show "
        "the diff\". Panes: chat (the conversation), files (project file browser), "
        "terminal (embedded shell), review (git diff), sessions (the session list). "
        "To show a URL or file in the preview pane, use open_preview instead."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "pane": {
                "type": "string",
                "enum": list(PANES),
                "description": "Which pane to reveal.",
            },
        },
        "required": ["pane"],
    },
}


registry.register(
    name="focus_pane",
    toolset="desktop_ui",
    schema=FOCUS_PANE_SCHEMA,
    handler=lambda args, **kw: focus_pane_tool(pane=args.get("pane", "")),
    emoji="🪟",
)
