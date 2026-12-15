import { useQueryClient } from "@tanstack/react-query";
import {
  useCallback,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  useSyncExternalStore,
} from "react";
import type {
  NativeTaskCommandMetadata,
  NativeTaskCreateIntent,
  NativeTaskSaveReceipt,
  NativeTaskSurface,
} from "../../adapters/native-task-surface";
import { useAuth } from "../../adapters/tasker-auth";
import { useTaskerClient } from "../../adapters/tasker-client-context";
import { useProjectStoreApi } from "../../adapters/tasker-project-store-context";
import { toCalendarDayString } from "@/lib/gantt-dates";
import {
  decodeProjectLabels,
  type ProjectLabelRecord,
} from "../lib/project-label-response";

export type NativeCreateValues = {
  title: string;
  description: string;
  priority: "no-priority" | "low" | "medium" | "high" | "urgent";
  assigneeId: string;
  startDate: Date | undefined;
  dueDate: Date | undefined;
  labels: ProjectLabelRecord[];
  createMore: boolean;
};
type Draft = { values: NativeCreateValues; revision: number };
type Attempt = {
  metadata: NativeTaskCommandMetadata | null;
  operation: "create" | "patch";
  targetId: string | null;
  revision: number;
  current: () => boolean;
  waiting: boolean;
  unresolved: boolean;
  confirmed: boolean;
};
const empty = (createMore = false): NativeCreateValues => ({
  title: "",
  description: "",
  priority: "no-priority",
  assigneeId: "",
  startDate: undefined,
  dueDate: undefined,
  labels: [],
  createMore,
});
const inactive = () => new Error("This task form is no longer active.");

/** Local form/draft state. Only the injected controller owns saves and recovery. */
export function useNativeTaskCreateDraft({
  native,
  projectId,
  status = "to-do",
  untitled,
  onClose,
}: {
  native: NativeTaskSurface;
  projectId: string;
  status?: string;
  untitled: string;
  onClose: () => void;
}) {
  const store = useProjectStoreApi();
  const auth = useAuth();
  const client = useTaskerClient(native.scope);
  const queryClient = useQueryClient();
  const permitted =
    auth.user?.id === native.scope.accountUserId &&
    auth.organization?.id === native.scope.organizationPublicId &&
    (auth.membershipRole === "owner" || auth.membershipRole === "editor") &&
    projectId === native.scope.projectPublicId &&
    store.scope.accountUserId === native.scope.accountUserId &&
    store.scope.organizationPublicId === native.scope.organizationPublicId &&
    store.scope.projectPublicId === native.scope.projectPublicId;
  const lifetime = useMemo(
    () => ({
      active: false,
      epoch: 0,
      busy: false,
      busyToken: null as symbol | null,
      uploads: 0,
      labelsPending: 0,
    }),
    [native, store, client],
  );
  const permission = useRef(false);
  const [draft, setDraft] = useState<Draft>(() => ({
    values: empty(),
    revision: 0,
  }));
  const latest = useRef(draft);
  const confirmedId = useRef<string | null>(null);
  const owned = useRef<Attempt | null>(null);
  const preparing = useRef<Promise<string | null> | null>(null);
  const labelEffects = useRef(
    new Map<string, { color: string; state: "confirmed" | "uncertain" }>(),
  );
  const workspaceLabelAttempts = useRef(new Set<string>());
  const uncertainWorkspaceLabel = useRef(false);
  const [taskId, setTaskId] = useState<string | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [uploads, setUploads] = useState(0);
  const [labelsPending, setLabelsPending] = useState(0);
  const [abandoned, setAbandoned] = useState(false);
  const abandonedRef = useRef(false);
  const [editorEpoch, setEditorEpoch] = useState(0);

  useLayoutEffect(() => {
    lifetime.active = true;
    lifetime.epoch++;
    return () => {
      lifetime.active = false;
      lifetime.epoch++;
    };
  }, [lifetime]);
  useLayoutEffect(() => {
    if (
      permission.current &&
      !permitted &&
      (owned.current || lifetime.busy || lifetime.labelsPending > 0)
    ) {
      // Retiring a form guard must not make the retained input a fresh create
      // when permission returns after the original request may have committed.
      abandonedRef.current = true;
      setAbandoned(true);
      setMessage(
        "Access changed while this form had saved or pending work. Your input is retained. Close this form and review the task before starting another save.",
      );
    }
    if (permission.current !== permitted) lifetime.epoch++;
    permission.current = permitted;
  }, [permitted, lifetime]);

  const capture = useCallback(() => {
    const epoch = lifetime.epoch;
    const storeCurrent = store.capture();
    return () =>
      lifetime.active &&
      lifetime.epoch === epoch &&
      permission.current &&
      native.isCurrent() &&
      storeCurrent();
  }, [lifetime, native, store]);
  const blockedNow = useCallback(
    () =>
      ["create", "patch"].some((operation) => {
        const value = native.commands.getSnapshot(
          operation as "create" | "patch",
        );
        return (
          value && value.phase !== "committed" && value.phase !== "rejected"
        );
      }),
    [native],
  );
  const subscribe = useCallback(
    (listener: () => void) => {
      if (!native.isCurrent()) return () => {};
      return native.commands.subscribe(listener);
    },
    [native],
  );
  const snapshot = useCallback(
    () =>
      ["create", "patch"]
        .map((operation) => {
          const value = native.commands.getSnapshot(
            operation as "create" | "patch",
          );
          return value
            ? `${value.commandId}:${value.phase}:${value.checking}`
            : "idle";
        })
        .join("|"),
    [native],
  );
  useSyncExternalStore(subscribe, snapshot, snapshot);

  function confirm(attempt: Attempt, receipt: NativeTaskSaveReceipt) {
    if (
      !attempt.current() ||
      owned.current !== attempt ||
      !attempt.metadata ||
      receipt.operation !== attempt.operation ||
      receipt.commandId !== attempt.metadata.commandId ||
      (attempt.targetId !== null && receipt.taskId !== attempt.targetId)
    )
      return false;
    attempt.confirmed = true;
    confirmedId.current = receipt.taskId;
    setTaskId(receipt.taskId);
    return true;
  }
  useLayoutEffect(() => {
    if (!native.isCurrent()) return;
    const stopResolved = native.commands.onResolved((receipt) => {
      const attempt = owned.current;
      if (!attempt || !confirm(attempt, receipt)) return;
      if (!attempt.waiting)
        setMessage(
          "The original save is confirmed. Your current input is retained; save any remaining changes when ready.",
        );
    });
    const stopState = native.commands.subscribe(() => {
      const attempt = owned.current;
      if (!attempt?.metadata || !attempt.current() || attempt.confirmed) return;
      const state = native.commands.getSnapshot(attempt.operation);
      if (state?.commandId === attempt.metadata.commandId) {
        if (state.phase === "unknown" || state.phase === "retryable")
          attempt.unresolved = true;
      } else if (attempt.unresolved) {
        abandonedRef.current = true;
        setAbandoned(true);
        setMessage(
          "Tracking stopped. This does not undo a saved task. Close this form and review the task before starting another.",
        );
      }
    });
    return () => {
      stopResolved();
      stopState();
    };
  }, [native, lifetime]);

  const setField = useCallback(
    <K extends keyof NativeCreateValues>(
      field: K,
      value:
        | NativeCreateValues[K]
        | ((previous: NativeCreateValues[K]) => NativeCreateValues[K]),
    ) => {
      if (!capture()()) return;
      const before = latest.current;
      let next =
        typeof value === "function" ? value(before.values[field]) : value;
      if (next instanceof Date)
        next = new Date(next.getTime()) as NativeCreateValues[K];
      if (field === "labels")
        next = (next as ProjectLabelRecord[]).map((label) => ({
          ...label,
        })) as NativeCreateValues[K];
      const changed = {
        values: { ...before.values, [field]: next },
        revision: before.revision + 1,
      };
      latest.current = changed;
      setDraft(changed);
    },
    [capture],
  );

  function intent(
    values: NativeCreateValues,
    attachment: boolean,
  ): NativeTaskCreateIntent {
    return Object.freeze({
      title: values.title.trim() || (attachment ? untitled : ""),
      description: values.description,
      status: attachment ? "planned" : status,
      priority: values.priority,
      assigneeId: values.assigneeId || null,
      startDate: values.startDate
        ? toCalendarDayString(values.startDate)
        : null,
      dueDate: values.dueDate ? toCalendarDayString(values.dueDate) : null,
    });
  }
  async function save(
    values: NativeTaskCreateIntent,
    revision: number,
    current: () => boolean,
  ) {
    if (!current()) throw inactive();
    const targetId = confirmedId.current;
    const attempt: Attempt = {
      metadata: null,
      operation: targetId ? "patch" : "create",
      targetId,
      revision,
      current,
      waiting: true,
      unresolved: false,
      confirmed: false,
    };
    owned.current = attempt;
    const options = {
      isCurrent: () => current() && owned.current === attempt,
      onCommand(metadata: NativeTaskCommandMetadata) {
        if (
          current() &&
          owned.current === attempt &&
          metadata.operation === attempt.operation &&
          metadata.taskId === targetId
        )
          attempt.metadata = metadata;
      },
    };
    try {
      const receipt = targetId
        ? await native.commands.patch(targetId, values, options)
        : await native.commands.create(values, options);
      if (!confirm(attempt, receipt)) throw inactive();
      return receipt;
    } finally {
      attempt.waiting = false;
    }
  }
  function failure() {
    setMessage(
      owned.current?.metadata
        ? "Your input is retained. Review the save status below before continuing."
        : "This draft was not submitted. Review its fields and any pending save before trying again.",
    );
  }
  const ensureDraftTask = useCallback(async (): Promise<string | null> => {
    const current = capture();
    if (!current() || abandonedRef.current) return null;
    if (confirmedId.current) return confirmedId.current;
    if (preparing.current) return preparing.current;
    if (lifetime.busy || blockedNow()) {
      setMessage(
        "Resolve the pending save before attaching a file. Your input is retained.",
      );
      return null;
    }
    const submitted = latest.current;
    const token = Symbol();
    lifetime.busyToken = token;
    lifetime.busy = true;
    setBusy(true);
    const pending = (async () => {
      try {
        const receipt = await save(
          intent(submitted.values, true),
          submitted.revision,
          current,
        );
        if (!current()) return null;
        setMessage(
          "A planned task draft is saved. Save this form to keep description changes and new attachment links.",
        );
        return receipt.taskId;
      } catch {
        if (current()) failure();
        return null;
      } finally {
        if (lifetime.busyToken === token) {
          lifetime.busyToken = null;
          lifetime.busy = false;
          if (lifetime.active) setBusy(false);
        }
      }
    })();
    preparing.current = pending;
    try {
      return await pending;
    } finally {
      if (preparing.current === pending) preparing.current = null;
    }
  }, [capture, native, status, untitled, lifetime, blockedNow]);

  async function invalidateNative(id: string | null, current: () => boolean) {
    const descriptors: Array<() => { queryKey: readonly unknown[] }> = [
      () => native.queries.board(),
    ];
    if (id)
      descriptors.push(
        () => native.queries.task(id),
        () => native.queries.activity(id),
      );
    for (const describe of descriptors) {
      if (!current()) throw inactive();
      await queryClient.invalidateQueries({ queryKey: describe().queryKey });
      if (!current()) throw inactive();
    }
  }
  async function postLabel(
    name: string,
    color: string,
    id: string | null,
    current: () => boolean,
  ) {
    if (!current()) throw inactive();
    const response = await client.scopedFetch("label", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        name,
        color,
        workspaceId: native.scope.organizationPublicId,
        ...(id ? { taskId: id } : {}),
      }),
    });
    if (!current() || !response.ok) throw inactive();
    const body: unknown = await response.json();
    if (!current()) throw inactive();
    const [label] = decodeProjectLabels([body], {
      workspaceId: native.scope.organizationPublicId,
      ...(id ? { taskId: id } : {}),
    });
    if (
      !label ||
      label.name !== name ||
      label.color !== color ||
      (!id && label.taskId !== null)
    )
      throw inactive();
    return label!;
  }
  async function createWorkspaceLabel(name: string, color: string) {
    const current = capture();
    name = name.trim();
    if (
      !current() ||
      !name ||
      lifetime.labelsPending > 0 ||
      workspaceLabelAttempts.current.has(name)
    )
      return false;
    workspaceLabelAttempts.current.add(name);
    lifetime.labelsPending++;
    setLabelsPending(lifetime.labelsPending);
    try {
      const label = await postLabel(name, color, null, current);
      if (!current()) return false;
      setField("labels", (labels) =>
        labels.some((value) => value.name === label.name)
          ? labels
          : [...labels, label],
      );
      await queryClient.invalidateQueries({
        queryKey: ["labels", native.scope.organizationPublicId],
      });
      if (!current()) return false;
      await invalidateNative(null, current);
      return current();
    } catch {
      if (current()) {
        uncertainWorkspaceLabel.current = true;
        setMessage(
          "Label creation could not be fully confirmed. Review the project labels before trying it again; your task input is retained.",
        );
      }
      return false;
    } finally {
      lifetime.labelsPending--;
      if (lifetime.active) setLabelsPending(lifetime.labelsPending);
    }
  }
  async function applyLabels(
    id: string,
    selected: ProjectLabelRecord[],
    current: () => boolean,
  ) {
    let complete = true;
    for (const label of selected) {
      if (!current()) throw inactive();
      const previous = labelEffects.current.get(label.name);
      if (previous) {
        if (previous.state !== "confirmed" || previous.color !== label.color)
          complete = false;
        continue;
      }
      // Mark before transmission: an uncertain compatibility POST is never replayed by Save.
      labelEffects.current.set(label.name, {
        color: label.color,
        state: "uncertain",
      });
      try {
        await postLabel(label.name, label.color, id, current);
        if (!current()) throw inactive();
        labelEffects.current.set(label.name, {
          color: label.color,
          state: "confirmed",
        });
        await invalidateNative(id, current);
      } catch {
        if (!current()) throw inactive();
        complete = false;
      }
    }
    for (const [name, effect] of labelEffects.current) {
      if (
        effect.state !== "confirmed" ||
        !selected.some(
          (label) => label.name === name && label.color === effect.color,
        )
      )
        complete = false;
    }
    return complete;
  }
  function close() {
    lifetime.active = false;
    lifetime.epoch++;
    onClose();
  }
  async function submit() {
    const current = capture();
    if (
      !current() ||
      lifetime.busy ||
      lifetime.uploads > 0 ||
      lifetime.labelsPending > 0 ||
      abandonedRef.current ||
      blockedNow()
    )
      return;
    const submitted = latest.current;
    if (!submitted.values.title.trim()) return;
    const selectedLabels = submitted.values.labels.map((label) => ({
      ...label,
    }));
    const token = Symbol();
    lifetime.busyToken = token;
    lifetime.busy = true;
    setBusy(true);
    setMessage(null);
    const existingId = confirmedId.current;
    const request = save(
      intent(submitted.values, false),
      submitted.revision,
      current,
    );
    // An attachment selected during ordinary create joins that exact creation.
    const preparation = existingId
      ? null
      : request.then(
          (value) => value.taskId,
          () => null,
        );
    if (preparation) preparing.current = preparation;
    try {
      const receipt = await request;
      if (!current()) return;
      let labelsComplete = await applyLabels(
        receipt.taskId,
        selectedLabels,
        current,
      );
      if (uncertainWorkspaceLabel.current) labelsComplete = false;
      if (!current()) return;
      for (const [name, effect] of labelEffects.current) {
        if (
          effect.state !== "confirmed" ||
          !latest.current.values.labels.some(
            (label) => label.name === name && label.color === effect.color,
          )
        )
          labelsComplete = false;
      }
      if (!labelsComplete) {
        setMessage(
          "The task is saved, but some label changes could not be confirmed or need review on the saved task. Your input is retained; saving again will not repeat those label requests.",
        );
      } else if (
        latest.current.revision !== submitted.revision ||
        lifetime.uploads > 0 ||
        lifetime.labelsPending > 0
      ) {
        setMessage(
          "The task is saved. Newer input or pending attachments are retained; save the remaining changes when ready.",
        );
      } else if (submitted.values.createMore) {
        lifetime.epoch++;
        const next = {
          values: empty(true),
          revision: latest.current.revision + 1,
        };
        latest.current = next;
        setDraft(next);
        confirmedId.current = null;
        setTaskId(null);
        owned.current = null;
        labelEffects.current.clear();
        workspaceLabelAttempts.current.clear();
        uncertainWorkspaceLabel.current = false;
        setEditorEpoch((value) => value + 1);
        setMessage("Task created. You can create another task.");
      } else close();
    } catch {
      if (current()) failure();
    } finally {
      if (preparing.current === preparation) preparing.current = null;
      // A successful create-more reset retires the submission guard, not this mounted form.
      if (lifetime.busyToken === token) {
        lifetime.busyToken = null;
        lifetime.busy = false;
        if (lifetime.active) setBusy(false);
      }
    }
  }
  const onUploadsPendingChange = useCallback(
    (count: number) => {
      if (!lifetime.active) return;
      lifetime.uploads = count;
      setUploads(count);
    },
    [lifetime],
  );

  return {
    values: draft.values,
    revision: draft.revision,
    setField,
    taskId,
    message,
    busy,
    uploads,
    labelsPending,
    abandoned,
    editorEpoch,
    permitted,
    blocked:
      busy ||
      uploads > 0 ||
      labelsPending > 0 ||
      abandoned ||
      blockedNow() ||
      !permitted ||
      !native.isCurrent(),
    capture,
    ensureDraftTask,
    submit,
    close,
    createWorkspaceLabel,
    onUploadsPendingChange,
    isLabelPending: () => lifetime.labelsPending > 0,
    touch: () => setField("labels", (labels) => labels),
  };
}
