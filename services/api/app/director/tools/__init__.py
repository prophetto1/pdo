# SPDX-License-Identifier: MIT
# Brought from Nous Research hermes-agent
# commit 4f675cf2fc1dede6a6f951f682c3232f41c4efb7 blob 3214b979e51443f7d451dc9b9a9aac194d925f81
# original path: tools/__init__.py
# Landed in PDO director package. Internal imports rewritten to app.director.*

#!/usr/bin/env python3
"""Tools package namespace.

Keep package import side effects minimal. Importing ``tools`` should not
eagerly import the full tool stack, because several subsystems load tools while
``app.director.pdo_cli.config`` is still initializing.

Callers should import concrete submodules directly, for example:

    import app.director.tools.web_tools
    from app.director.tools import browser_tool

Python will resolve those submodules via the package path without needing them
to be re-exported here.
"""


def check_file_requirements():
    """File tools only require terminal backend availability."""
    from .terminal_tool import check_terminal_requirements

    return check_terminal_requirements()


__all__ = ["check_file_requirements"]
