import type { TaskerTransport } from "./tasker-client";

export type TaskerServiceFailure = "authorization" | "unreachable" | null;

type CreateTaskerSurfaceTransportOptions = {
  isMounted: () => boolean;
  setServiceFailure: (failure: TaskerServiceFailure) => void;
  transport: TaskerTransport;
};

export function isTaskerRequestCancellation(
  error: unknown,
  signal?: AbortSignal | null,
): boolean {
  if (signal?.aborted) return true;
  return (
    typeof error === "object" &&
    error !== null &&
    "name" in error &&
    error.name === "AbortError"
  );
}

export function createTaskerSurfaceTransport({
  isMounted,
  setServiceFailure,
  transport,
}: CreateTaskerSurfaceTransportOptions): TaskerTransport {
  return async (input, init) => {
    try {
      const response = await transport(input, init);
      if (!init?.signal?.aborted && isMounted()) {
        if (response.status === 401 || response.status === 403) {
          setServiceFailure("authorization");
        } else if (response.status >= 500) {
          setServiceFailure("unreachable");
        } else {
          // Clear sticky failure after any successful/client response so a
          // single blip does not brick Tasks until full remount.
          setServiceFailure(null);
        }
      }
      return response;
    } catch (error) {
      if (isTaskerRequestCancellation(error, init?.signal)) {
        throw error;
      }
      if (isMounted()) {
        setServiceFailure("unreachable");
      }
      throw error;
    }
  };
}
