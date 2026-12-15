import { useNativeTaskSurface } from "../../adapters/native-task-context";
import { withTaskerClient } from "../../adapters/tasker-client";
import { useTaskerClient } from "../../adapters/tasker-client-context";
import { useParams } from "../../adapters/tasker-router";

/** Keep the confirmed compatibility response with the host that issued the mutation. */
export function useCompatibilityTaskWrite() {
  const { workspaceId, projectId } = useParams();
  const scope = {
    organizationPublicId: workspaceId,
    projectPublicId: projectId,
  };
  const client = useTaskerClient(scope);
  const native = useNativeTaskSurface(scope);
  return async function write<T>(operation: () => Promise<T>): Promise<T> {
    if (native && !native.isCurrent())
      throw new Error("Task surface is no longer active.");
    const result = await withTaskerClient(client, operation);
    if (native && !native.isCurrent())
      throw new Error("Task surface is no longer active.");
    native?.refreshReads();
    return result;
  };
}
