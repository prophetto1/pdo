// @ts-nocheck
/**
 * Donor leftover: module-level QueryClient.
 *
 * Host-mounted Tasker (Lia) must NOT use this singleton. Invalidations would
 * hit a client that is not under LiaQueryProvider, isolating TaskerNotesView /
 * useProjectNotes even when projectNotesQueryKey matches.
 *
 * Components must call `useQueryClient()` from the ambient provider instead.
 * Accessing this export throws so misuse fails loudly.
 */
import type { QueryClient } from "@tanstack/react-query";

const message =
  "lia-tasker: do not import @/query-client — use useQueryClient() from the ambient host LiaQueryProvider";

function ban(): never {
  throw new Error(message);
}

const queryClient = new Proxy({} as QueryClient, {
  get() {
    return ban();
  },
  apply() {
    return ban();
  },
});

export default queryClient;
