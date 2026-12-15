import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  useSyncExternalStore,
} from "react";
import { useNativeTaskSurface } from "../../adapters/native-task-context";
import { useNativeTaskFieldMutation } from "./mutations/task/use-native-task-field-mutation";

type Draft = {
  owner: string;
  value: string;
  dirty: boolean;
  revision: number;
  acknowledged: number | null;
  message: string | null;
};

/** Local editor state only. The injected command controller owns every save. */
export function useNativeTaskTextDraft({
  taskId,
  field,
  serverValue,
  canEdit,
  delay,
}: {
  taskId: string;
  field: "title" | "description";
  serverValue: string | undefined;
  canEdit: boolean;
  delay: number;
}) {
  const native = useNativeTaskSurface();
  const mutation = useNativeTaskFieldMutation(field);
  const owner = `${native?.identity ?? "legacy"}:${taskId}:${field}`;
  const initial = (): Draft => ({
    owner,
    value: serverValue ?? "",
    dirty: false,
    revision: 0,
    acknowledged: null,
    message: null,
  });
  const [draft, setDraft] = useState<Draft>(initial);
  const current = useRef(draft);
  const permission = useRef(false);
  const lifetime = useMemo(
    () => ({
      active: false,
      busy: false,
      timer: null as ReturnType<typeof setTimeout> | null,
    }),
    [native, taskId, field],
  );
  const cancel = useCallback(() => {
    if (lifetime.timer !== null) clearTimeout(lifetime.timer);
    lifetime.timer = null;
  }, [lifetime]);
  function replace(next: Draft) {
    current.current = next;
    setDraft(next);
  }
  useLayoutEffect(() => {
    lifetime.active = true;
    if (current.current.owner !== owner) replace(initial());
    return () => {
      lifetime.active = false;
      cancel();
    };
  }, [lifetime, owner]);
  useLayoutEffect(() => {
    permission.current = canEdit && serverValue !== undefined;
    if (!permission.current) cancel();
  }, [canEdit, serverValue, lifetime]);
  const blockedNow = useCallback(
    () =>
      ["create", "patch"].some((operation) => {
        const state = native?.commands.getSnapshot(
          operation as "create" | "patch",
        );
        return (
          state && state.phase !== "committed" && state.phase !== "rejected"
        );
      }),
    [native],
  );
  const subscribe = useCallback(
    (listener: () => void) =>
      native?.commands.subscribe(() => {
        // Do not re-arm text retained across another pending/uncertain save,
        // even if that command resolves before the original timer would fire.
        if (blockedNow()) cancel();
        listener();
      }) ?? (() => {}),
    [native, blockedNow, cancel],
  );
  const snapshot = useCallback(
    () =>
      ["create", "patch"]
        .map(
          (operation) =>
            native?.commands.getSnapshot(operation as "create" | "patch")
              ?.phase ?? "idle",
        )
        .join(":"),
    [native],
  );
  const phase = useSyncExternalStore(subscribe, snapshot, snapshot);
  const blocked = () =>
    phase
      .split(":")
      .some((value) => !["idle", "committed", "rejected"].includes(value));
  useEffect(() => {
    if (
      !native ||
      !lifetime.active ||
      serverValue === undefined ||
      current.current.owner !== owner
    )
      return;
    const latest = current.current;
    if (!latest.dirty && latest.value !== serverValue)
      replace({ ...latest, value: serverValue });
    // A→B→A must remain dirty even if the pre-B cache still equals the newer A.
    // Only confirmation of this exact draft revision permits equality to settle it.
    else if (
      latest.dirty &&
      latest.acknowledged === latest.revision &&
      latest.value === serverValue &&
      !blockedNow() &&
      !lifetime.busy
    )
      replace({ ...latest, dirty: false, message: null });
  }, [
    native,
    owner,
    serverValue,
    lifetime,
    phase,
    draft.acknowledged,
    draft.revision,
    draft.message,
  ]);

  async function submit(captured: Draft) {
    cancel();
    if (
      !native ||
      !mutation ||
      !lifetime.active ||
      !permission.current ||
      current.current.owner !== owner ||
      current.current.revision !== captured.revision ||
      !captured.dirty
    )
      return;
    if (blockedNow() || lifetime.busy) {
      replace({
        ...current.current,
        message:
          "Your edited text is retained. Resolve the pending save before saving this text.",
      });
      return;
    }
    lifetime.busy = true;
    replace({ ...current.current, message: "Saving text…" });
    try {
      await mutation.mutateAsync({
        id: taskId,
        projectId: native.scope.projectPublicId,
        [field]: captured.value,
      });
      if (!lifetime.active || current.current.owner !== owner) return;
      const latest = current.current;
      replace({
        ...latest,
        acknowledged: captured.revision,
        message:
          latest.revision === captured.revision
            ? "Text saved. Refreshing current task…"
            : "Your newer text is retained. Save it when ready.",
      });
    } catch {
      if (lifetime.active && current.current.owner === owner)
        replace({
          ...current.current,
          message:
            "Your edited text is retained. Review the save status before saving it again.",
        });
    } finally {
      if (lifetime.active) {
        lifetime.busy = false;
        // Recheck convergence even when the current read arrived before the receipt.
        replace({ ...current.current });
      }
    }
  }
  function change(value: string) {
    if (!lifetime.active || !permission.current || !native) return;
    cancel();
    const latest = current.current;
    const retainForExplicitSave = blockedNow() || lifetime.busy;
    const captured = {
      ...latest,
      owner,
      value,
      dirty: true,
      revision: latest.revision + 1,
      message: retainForExplicitSave
        ? "Your edited text is retained. Resolve the pending save before saving this text."
        : null,
    };
    replace(captured);
    if (retainForExplicitSave) return;
    lifetime.timer = setTimeout(() => {
      void submit(captured);
    }, delay);
  }
  if (!native) return null;
  const displayed = draft.owner === owner ? draft : initial();
  return {
    value: displayed.value,
    dirty: displayed.dirty,
    message: displayed.message,
    editable: canEdit && serverValue !== undefined,
    canSave:
      canEdit &&
      serverValue !== undefined &&
      displayed.dirty &&
      !blocked() &&
      !lifetime.busy &&
      (field !== "title" || Boolean(displayed.value.trim())),
    change,
    save() {
      void submit(current.current);
    },
  };
}
