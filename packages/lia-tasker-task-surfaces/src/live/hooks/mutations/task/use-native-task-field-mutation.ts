import { useMutation } from "@tanstack/react-query";
import { useLayoutEffect, useMemo } from "react";
import { useNativeTaskSurface } from "../../../../adapters/native-task-context";
import type {
  NativeTaskPatchIntent,
  NativeTaskSaveReceipt,
  NativeTaskSurface,
} from "../../../../adapters/native-task-surface";
import { useProjectStoreApi } from "../../../../adapters/tasker-project-store-context";
import { useParams } from "../../../../adapters/tasker-router";

export type NativeTaskField = Exclude<keyof NativeTaskPatchIntent, "position">;
export type NativeTaskFieldInput = Readonly<{
  id: string;
  projectId: string;
  title?: unknown;
  description?: unknown;
  status?: unknown;
  priority?: unknown;
  userId?: unknown;
  startDate?: unknown;
  dueDate?: unknown;
}>;
type Submission = Readonly<{
  native: NativeTaskSurface;
  taskId: string;
  intent: NativeTaskPatchIntent;
  variables: NativeTaskFieldInput;
  current: () => boolean;
}>;
type Callbacks = {
  onSuccess?: (
    receipt: NativeTaskSaveReceipt,
    variables: NativeTaskFieldInput,
  ) => void;
  onError?: (error: Error, variables: NativeTaskFieldInput) => void;
  onSettled?: (
    receipt: NativeTaskSaveReceipt | undefined,
    error: Error | null,
    variables: NativeTaskFieldInput,
  ) => void;
};
const inactive = () => new Error("Task surface is no longer active.");
function valueOf(source: object, field: string): unknown {
  const descriptor = Object.getOwnPropertyDescriptor(source, field);
  if (!descriptor || !("value" in descriptor))
    throw new Error("Choose a task field value before saving.");
  return descriptor.value;
}

/** Adapts a named field action, never a whole-task snapshot or another queue. */
export function useNativeTaskFieldMutation(field: NativeTaskField) {
  const { workspaceId, projectId } = useParams();
  const native = useNativeTaskSurface({
    organizationPublicId: workspaceId,
    projectPublicId: projectId,
  });
  const store = useProjectStoreApi();
  const lifetime = useMemo(
    () => ({ active: false }),
    [native, store, workspaceId, projectId],
  );
  useLayoutEffect(() => {
    lifetime.active = true;
    return () => {
      lifetime.active = false;
    };
  }, [lifetime]);
  const mutation = useMutation<NativeTaskSaveReceipt, Error, Submission>({
    retry: false,
    mutationFn: async (submission) => {
      if (!submission.current()) throw inactive();
      const receipt = await submission.native.commands.patch(
        submission.taskId,
        submission.intent,
      );
      if (!submission.current()) throw inactive();
      return receipt;
    },
  });

  function capture(source: NativeTaskFieldInput): Submission {
    if (!native || !lifetime.active) throw inactive();
    const guard = store.capture();
    const current = () => lifetime.active && guard();
    if (
      !current() ||
      store.scope.accountUserId !== native.scope.accountUserId ||
      store.scope.organizationPublicId !== native.scope.organizationPublicId ||
      store.scope.projectPublicId !== native.scope.projectPublicId
    )
      throw inactive();
    const id = valueOf(source, "id");
    const project = valueOf(source, "projectId");
    if (typeof id !== "string" || project !== projectId)
      throw new Error(
        "Task mutation project does not match the mounted Lia scope.",
      );
    const inputField = field === "assigneeId" ? "userId" : field;
    let value = valueOf(source, inputField);
    if (field === "assigneeId" && value === "") value = null;
    if (field === "description" && value === null) value = "";
    if (value !== null && typeof value !== "string")
      throw new Error("Choose a valid task field value before saving.");
    const intent = Object.freeze({ [field]: value }) as NativeTaskPatchIntent;
    return Object.freeze({
      native,
      taskId: id,
      intent,
      current,
      variables: Object.freeze({ id, projectId, [inputField]: value }),
    });
  }
  async function mutateAsync(
    source: NativeTaskFieldInput,
    callbacks?: Callbacks,
  ) {
    // Capture synchronously before the first await/mutation lifecycle callback.
    const submission = capture(source);
    let result: NativeTaskSaveReceipt;
    try {
      result = await mutation.mutateAsync(submission);
      if (!submission.current()) throw inactive();
    } catch (error) {
      if (submission.current()) {
        callbacks?.onError?.(error as Error, submission.variables);
        if (submission.current())
          callbacks?.onSettled?.(
            undefined,
            error as Error,
            submission.variables,
          );
      }
      throw error;
    }
    callbacks?.onSuccess?.(result, submission.variables);
    if (submission.current())
      callbacks?.onSettled?.(result, null, submission.variables);
    return result;
  }
  if (!native) return null;
  return {
    ...mutation,
    mutateAsync,
    mutate(source: NativeTaskFieldInput, callbacks?: Callbacks) {
      void mutateAsync(source, callbacks).catch(() => undefined);
    },
  };
}
