import { useTranslation } from "react-i18next";
import LegacyTaskTitle from "../../../../donor/apps/web/src/components/task/task-title";
import { useNativeTaskSurface } from "../../../adapters/native-task-context";
import useGetTask from "../../hooks/queries/task/use-get-task";
import { useWorkspacePermission } from "../../hooks/use-workspace-permission";
import { useNativeTaskTextDraft } from "../../hooks/use-native-task-text-draft";

function NativeTaskTitle({ taskId }: { taskId: string }) {
  const { t } = useTranslation();
  const { data: task } = useGetTask(taskId);
  const { canManageTasks } = useWorkspacePermission();
  const draft = useNativeTaskTextDraft({
    taskId,
    field: "title",
    serverValue: task?.title,
    canEdit: canManageTasks(),
    delay: 800,
  })!;
  return (
    <div>
      <input
        aria-label="Task title"
        type="text"
        value={draft.value}
        readOnly={!draft.editable}
        placeholder={t("tasks:detail.titlePlaceholder")}
        className="block h-auto w-full appearance-none border-0 bg-transparent p-0 font-heading text-[2rem] leading-[1.15] font-semibold tracking-[-0.02em] text-foreground outline-none placeholder:text-foreground/45"
        onChange={(event) => draft.change(event.target.value)}
      />
      {draft.dirty && (
        <div className="mt-2 flex items-center gap-2 text-sm">
          <button
            type="button"
            className="rounded border px-2 py-1 disabled:opacity-50"
            disabled={!draft.canSave}
            onClick={draft.save}
          >
            Save title
          </button>
          {draft.message && <span role="status">{draft.message}</span>}
        </div>
      )}
    </div>
  );
}
export default function TaskTitle({ taskId }: { taskId: string }) {
  const native = useNativeTaskSurface();
  return native ? (
    <NativeTaskTitle key={`${native.identity}:${taskId}`} taskId={taskId} />
  ) : (
    <LegacyTaskTitle taskId={taskId} />
  );
}
