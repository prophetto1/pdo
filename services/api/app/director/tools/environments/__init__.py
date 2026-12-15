# SPDX-License-Identifier: MIT
# Brought from Nous Research hermes-agent
# commit 4f675cf2fc1dede6a6f951f682c3232f41c4efb7 blob 0134dc16dcb88d31fc83be75bafa82d29d8f8fb4
# original path: tools/environments/__init__.py
# Landed in PDO director package. Internal imports rewritten to app.director.*

"""PDO execution environment backends.

Each backend provides the same interface (BaseEnvironment ABC) for running
shell commands in a specific execution context: local, Docker, SSH,
Singularity, Modal, Daytona, or Vercel Sandbox. (Modal additionally has
direct and Nous-managed modes, selected via terminal.modal_mode.)

The terminal_tool.py factory (_create_environment) selects the backend
based on the TERMINAL_ENV configuration.
"""

from app.director.tools.environments.base import BaseEnvironment

__all__ = ["BaseEnvironment"]
