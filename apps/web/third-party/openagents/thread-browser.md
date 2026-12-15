# Conversation browser

The PDO conversation Browser adapts the active tab, controller lease, live viewport and reconnect patterns from OpenAgents at `4d8890c382ae0951ee29090ace8d292232099a3c`. These workspace components and the local browser implementation are covered by the [upstream Apache 2.0 license](LICENSE.Apache-2.0).

| Upstream source | PDO adaptation |
| --- | --- |
| `workspace/frontend/components/browser/browser-tab-strip.tsx` | Selected tab title in the current conversation |
| `workspace/frontend/components/browser/use-browser-control.ts` | Per-view claim, renewal, release and stale-response handling |
| `workspace/frontend/components/browser/browser-recovery-card.tsx` | Reconnect to the same tab when its frame becomes unavailable |
| `workspace/frontend/components/chat/thread-live-browser.tsx` | Conversation-bound live frame with visible controller |
| `workspace/backend/app/browser.py` | Scaled click coordinates map to the actual tab viewport |

PDO resolves membership, chat and runtime identity. Its local runtime publishes a specific browser target and remains responsible for the lifetime of its browser.
