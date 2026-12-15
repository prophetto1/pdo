import { useLayoutEffect, useMemo, useSyncExternalStore } from "react";
import { useNativeTaskSurface } from "../../adapters/native-task-context";
import type {
  NativeTaskBoard,
  NativeTaskCommandState,
} from "../../adapters/native-task-surface";
import { useProjectStoreApi } from "../../adapters/tasker-project-store-context";
import { isNativeTaskBoard } from "../../adapters/tasker-read-model";
import { toast } from "../../../donor/apps/web/src/lib/toast";
import type { TaskListChange } from "../lib/native-task-reorder";

const idle = () => null;
const unsubscribe = () => () => undefined;
const unresolved = (state: NativeTaskCommandState | null) =>
  state !== null && ["sending", "unknown", "retryable"].includes(state.phase);

export function useNativeTaskListActions() {
  const native = useNativeTaskSurface();
  const store = useProjectStoreApi();
  const lifetime = useMemo(
    () => ({ active: false, running: false }),
    [native, store],
  );
  useLayoutEffect(() => {
    lifetime.active = true;
    return () => {
      lifetime.active = false;
    };
  }, [lifetime]);
  const pending = useSyncExternalStore(
    native?.commands.subscribe ?? unsubscribe,
    () => native?.commands.getSnapshot("patch") ?? null,
    idle,
  );

  async function run(
    select: (board: NativeTaskBoard) => TaskListChange[],
    success?: (count: number) => void,
  ) {
    if (
      !native ||
      !lifetime.active ||
      lifetime.running ||
      unresolved(native.commands.getSnapshot("patch"))
    )
      return;
    const active = store.capture();
    const current = () => lifetime.active && active() && native.isCurrent();
    const board = store.store.getState().project;
    if (!current() || !board || !isNativeTaskBoard(board)) return;
    let changes: TaskListChange[];
    try {
      changes = select(board);
    } catch (error) {
      toast.error(
        error instanceof Error ? error.message : "Check the current task list.",
      );
      return;
    }
    lifetime.running = true;
    let confirmed = 0;
    try {
      for (const { taskId, intent } of changes) {
        if (!current()) return;
        await native.commands.patch(taskId, intent, { isCurrent: current });
        confirmed++;
      }
      if (current() && confirmed > 0) success?.(confirmed);
    } catch {
      if (current()) {
        const next = unresolved(native.commands.getSnapshot("patch"))
          ? "Resolve the pending save before continuing."
          : "Check the current task state.";
        toast.error(
          `Stopped after ${confirmed} confirmed change${confirmed === 1 ? "" : "s"}. ${next}`,
        );
      }
    } finally {
      lifetime.running = false;
    }
  }
  return { native, blocked: unresolved(pending), run };
}
