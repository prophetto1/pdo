# SPDX-License-Identifier: MIT
# Brought from Nous Research hermes-agent
# commit 4f675cf2fc1dede6a6f951f682c3232f41c4efb7 blob b75a03cd985fc11305bfd112cefe8603421cc178
# original path: agent/pet/generate/__init__.py
# Landed in PDO director package. Internal imports rewritten to app.director.*

"""Pet generation — base-draft → hatch pipeline.

Public surface used by the gateway RPCs, the CLI ``pdo pets generate``
command, and tests:

- :func:`generate_base_drafts` / :func:`hatch_pet` — the two-step flow.
- :class:`HatchResult`, :class:`GenerationError`.
- :mod:`atlas` — deterministic frame extraction + atlas composition/validation.

Image generation is delegated to the active reference-capable
:class:`~agent.image_gen_provider.ImageGenProvider` (OpenAI gpt-image-2 or Krea);
atlas assembly is fully deterministic so it's testable without any API calls.
"""

from __future__ import annotations

from app.director.agent.pet.generate.imagegen import GenerationError
from app.director.agent.pet.generate.orchestrate import (
    HatchResult,
    generate_base_drafts,
    hatch_pet,
)

__all__ = [
    "GenerationError",
    "HatchResult",
    "generate_base_drafts",
    "hatch_pet",
]
