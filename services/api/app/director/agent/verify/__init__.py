# SPDX-License-Identifier: MIT
# Brought from Nous Research hermes-agent
# commit 4f675cf2fc1dede6a6f951f682c3232f41c4efb7 blob e9e1a89e63624ddc79a837aec50044eda38c6e10
# original path: agent/verify/__init__.py
# Landed in PDO director package. Internal imports rewritten to app.director.*

"""Project verification subsystem.

Ported from superagent-ai/grok-cli's verify subsystem (scoped):
static run-recipe detection, a persisted environment manifest, and a
smoke-test runner used by the ``pdo verify`` CLI command.

Sources:
- https://github.com/superagent-ai/grok-cli/blob/main/src/verify/recipes.ts
- https://github.com/superagent-ai/grok-cli/blob/main/src/verify/environment.ts
"""

from app.director.agent.verify.environment import (
    load_manifest,
    load_or_detect,
    manifest_path,
    save_manifest,
)
from app.director.agent.verify.recipes import Recipe, detect_package_manager, detect_recipe
from app.director.agent.verify.runner import (
    PhaseResult,
    ReadinessResult,
    VerifyResult,
    run_verify,
)

__all__ = [
    "Recipe",
    "detect_recipe",
    "detect_package_manager",
    "load_manifest",
    "save_manifest",
    "load_or_detect",
    "manifest_path",
    "run_verify",
    "PhaseResult",
    "ReadinessResult",
    "VerifyResult",
]
