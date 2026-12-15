# OpenCode provider-runtime provenance

PDO adopts a bounded HTTP provider-protocol capability from the MIT-licensed
OpenCode repository. The donor is pinned to commit
`38e10eb1408feb700021b8e8766fb0ab41bf84e2` from
`https://github.com/sst/opencode`.

The executable adoption boundary is the 45-row
`packages/provider-runtime/SOURCE_MANIFEST.json`. It contains 36 byte-identical
TAKE rows and nine reviewed ADAPT rows. The adaptations replace the two required
OpenCode schema imports with a local minimum schema module, remove the WebSocket
transport, and trim provider exports to OpenAI, Anthropic, Google Gemini, xAI,
and fixed OpenAI-compatible profiles.

PDO does not adopt OpenCode's product shell, project or session persistence,
credential or OAuth custody, plugin loader, package installation, polling,
database, CLI/TUI, GitHub Copilot, Azure, Amazon Bedrock, Cloudflare, OpenRouter,
or WebSocket provider surfaces. PDO owns provider connections, encrypted
credentials, target policy, readiness, Service Roles, agent/session identity,
process supervision, and public APIs.

The committed `LICENSE` is the donor MIT notice with LF-normalized worktree
bytes. Custody checks bind the license, donor commit, exact source destinations,
donor blob IDs, local SHA-256 values, exclusions, and parity-test identifiers.
