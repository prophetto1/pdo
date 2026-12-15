import { useLayoutEffect, useRef, useState, useSyncExternalStore } from "react";
import { useNativeTaskSurface } from "../../../adapters/native-task-context";
import type {
  NativeTaskCommandState,
  NativeTaskOperation,
  NativeTaskSurface,
} from "../../../adapters/native-task-surface";
import { useProjectStoreApi } from "../../../adapters/tasker-project-store-context";
import { useParams } from "../../../adapters/tasker-router";

const noCommand = () => null;
const buttonClass =
  "rounded border border-border px-2 py-1 disabled:opacity-50";
type Action = "check" | "retry" | "abandon";

function CommandPanel({
  native,
  state,
}: {
  native: NativeTaskSurface;
  state: NativeTaskCommandState;
}) {
  const store = useProjectStoreApi();
  const lifetime = useRef({ active: false, generation: 0 });
  const acting = useRef(false);
  const [busy, setBusy] = useState(false);
  const [confirmAbandon, setConfirmAbandon] = useState(false);
  const [feedback, setFeedback] = useState<string | null>(null);
  useLayoutEffect(() => {
    lifetime.current.active = true;
    lifetime.current.generation++;
    // Reader identity is shared by multiple command leases. Reset only this
    // panel's action state when its actual capability changes, not the form.
    acting.current = false;
    setBusy(false);
    setConfirmAbandon(false);
    setFeedback(null);
    return () => {
      lifetime.current.active = false;
      lifetime.current.generation++;
    };
  }, [native]);

  const currentView = () => {
    const view = native.commands.getSnapshot(state.operation);
    if (
      !lifetime.current.active ||
      !store.capture()() ||
      !view ||
      view.commandId !== state.commandId
    )
      return null;
    return view;
  };
  const eligible = (view: NativeTaskCommandState, action: Action) => {
    if (acting.current || view.checking || view.phase === "sending")
      return false;
    if (action === "retry") return view.canRetry;
    if (action === "abandon") return view.canAbandon;
    return view.phase === "unknown" || view.phase === "retryable";
  };
  const run = (action: Action) => {
    const view = currentView();
    if (
      !view ||
      !eligible(view, action) ||
      (action === "abandon" && !confirmAbandon)
    )
      return;
    const storeCurrent = store.capture();
    const generation = lifetime.current.generation;
    const current = () =>
      lifetime.current.active &&
      lifetime.current.generation === generation &&
      storeCurrent() &&
      native.commands.getSnapshot(state.operation)?.commandId ===
        state.commandId;
    acting.current = true;
    setBusy(true);
    setFeedback(null);
    void (async () => {
      try {
        if (!current()) return;
        if (action === "check")
          await native.commands.check(state.operation, state.commandId);
        else if (action === "retry")
          await native.commands.retry(state.operation, state.commandId);
        else if (!native.commands.abandon(state.operation, state.commandId)) {
          if (current())
            setFeedback(
              "This save changed. Check its current status before continuing.",
            );
        }
      } catch {
        if (current())
          setFeedback(
            "The action could not be completed. Check this save's current status before continuing.",
          );
      } finally {
        if (lifetime.current.generation === generation) {
          acting.current = false;
          if (current()) setBusy(false);
        }
      }
    })();
  };
  const blocked = busy || state.checking || state.phase === "sending";
  const unresolved = state.phase === "unknown" || state.phase === "retryable";
  const title = state.operation === "create" ? "Task creation" : "Task changes";
  const message = {
    sending: "Saving…",
    unknown: "Save outcome unknown",
    retryable: "Save not completed",
    rejected: "Save rejected",
    committed:
      state.operation === "create" ? "Task created." : "Task changes saved.",
  }[state.phase];

  return (
    <section
      aria-label={`${title} save`}
      className="shrink-0 border-b border-border px-3 py-2 text-sm"
    >
      <p role="status">
        <span className="font-medium">{title}: </span>
        {message}
      </p>
      {state.phase === "unknown" ? (
        <p>
          We could not confirm whether this change was saved. Check its result
          before starting another save.
        </p>
      ) : null}
      {state.phase === "retryable" ? (
        <p>You can retry the original save or review the current task state.</p>
      ) : null}
      {state.phase === "rejected" ? (
        <p>Review your changes and access before trying again.</p>
      ) : null}
      {state.referenceId ? (
        <p>
          Support reference: <code>{state.referenceId}</code>
        </p>
      ) : null}
      {unresolved && !state.canRetry ? (
        <p>
          The original save content is unavailable for retry. Checking the
          result will not resend it.
        </p>
      ) : null}
      {state.checking ? <p role="status">Checking save…</p> : null}
      {feedback ? <p role="alert">{feedback}</p> : null}
      {unresolved ? (
        <div className="mt-2 flex flex-wrap gap-2">
          <button
            type="button"
            className={buttonClass}
            disabled={blocked}
            onClick={() => run("check")}
          >
            Check save
          </button>
          {state.canRetry ? (
            <button
              type="button"
              className={buttonClass}
              disabled={blocked}
              onClick={() => run("retry")}
            >
              Retry original save
            </button>
          ) : null}
          {state.canAbandon && !confirmAbandon ? (
            <button
              type="button"
              className={buttonClass}
              disabled={blocked}
              onClick={() => {
                const view = currentView();
                if (view && eligible(view, "abandon")) setConfirmAbandon(true);
              }}
            >
              Stop tracking this save
            </button>
          ) : null}
        </div>
      ) : null}
      {confirmAbandon && state.canAbandon ? (
        <div className="mt-2 space-y-2">
          <p>
            Stopping tracking does not undo a change that may already be saved.
            Check the current task state before saving again.
          </p>
          <div className="flex flex-wrap gap-2">
            <button
              type="button"
              className={buttonClass}
              disabled={blocked}
              onClick={() => setConfirmAbandon(false)}
            >
              Keep tracking
            </button>
            <button
              type="button"
              className={buttonClass}
              disabled={blocked}
              onClick={() => run("abandon")}
            >
              Confirm stop tracking
            </button>
          </div>
        </div>
      ) : null}
    </section>
  );
}

function CommandSlot({
  native,
  operation,
}: {
  native: NativeTaskSurface;
  operation: NativeTaskOperation;
}) {
  const state = useSyncExternalStore(
    native.commands.subscribe,
    () => native.commands.getSnapshot(operation),
    noCommand,
  );
  return state ? (
    <CommandPanel
      key={`${native.identity}:${operation}:${state.commandId}`}
      native={native}
      state={state}
    />
  ) : null;
}

/** Displays the existing controller; owns neither commands nor mutation payloads. */
export function NativeTaskSaveState() {
  const params = useParams();
  const native = useNativeTaskSurface({
    organizationPublicId: params.workspaceId,
    projectPublicId: params.projectId,
  });
  const store = useProjectStoreApi();
  if (
    !native ||
    native.scope.accountUserId !== store.scope.accountUserId ||
    native.scope.organizationPublicId !== store.scope.organizationPublicId ||
    native.scope.projectPublicId !== store.scope.projectPublicId
  ) {
    throw new Error(
      "Native task save controls require the matching Lia capability and store.",
    );
  }
  return (
    <>
      <CommandSlot native={native} operation="create" />
      <CommandSlot native={native} operation="patch" />
    </>
  );
}
