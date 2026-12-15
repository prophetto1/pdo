# SPDX-License-Identifier: MIT
# Brought from Nous Research hermes-agent
# commit 4f675cf2fc1dede6a6f951f682c3232f41c4efb7 blob 41136f9b639ed85935d593ec7a642e1a5989b137
# original path: agent/__init__.py
# Landed in PDO director package. Internal imports rewritten to app.director.*

"""Agent internals -- extracted modules from run_agent.py.

These modules contain pure utility functions and self-contained classes
that were previously embedded in the 3,600-line run_agent.py. Extracting
them makes run_agent.py focused on the DirectorAgent orchestrator class.
"""

from . import jiter_preload as _jiter_preload  # noqa: F401
