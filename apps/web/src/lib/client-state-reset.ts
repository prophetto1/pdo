import type { QueryClient } from '@tanstack/react-query'

import { resetChatDraftStore } from '../stores/chat-draft-store.ts'
import { resetChatSubmissionStore } from '../stores/chat-submission-store.ts'
import { resetShellUiStore } from '../stores/shell-ui-store.ts'
import { resetWorkbenchViewStore } from '../stores/workbench-view-store.ts'

/** Clear all browser-owned state when the authenticated principal is lost. */
export function resetClientState(queryClient: QueryClient) {
  queryClient.clear()
  resetChatSubmissionStore()
  resetChatDraftStore()
  resetWorkbenchViewStore()
  resetShellUiStore()
}
