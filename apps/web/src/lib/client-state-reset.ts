import type { QueryClient } from '@tanstack/react-query'

import { resetChatDraftStore } from '../stores/chat-draft-store.ts'
import { resetChatSubmissionStore } from '../stores/chat-submission-store.ts'
import { resetShellUiStore } from '../stores/shell-ui-store.ts'
import { resetWorkbenchViewStore } from '../stores/workbench-view-store.ts'

const sessionFences = new Set<() => void>()

export function registerClientStateFence(fence: () => void) {
  sessionFences.add(fence)
  return () => { sessionFences.delete(fence) }
}

/** Clear all browser-owned state when the authenticated principal is lost. */
export function resetClientState(queryClient: QueryClient) {
  for (const fence of sessionFences) fence()
  queryClient.clear()
  resetChatSubmissionStore()
  resetChatDraftStore()
  resetWorkbenchViewStore()
  resetShellUiStore()
}
