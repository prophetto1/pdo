// @ts-nocheck
import { X } from "@tasker/icons";
import { useLayoutEffect, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { Button } from "@/components/ui/button";
import { Calendar } from "@/components/ui/calendar";
import {
  Popover,
  PopoverContent,
  PopoverTrigger,
} from "@/components/ui/popover";
import { useNativeTaskFieldMutation } from "../../hooks/mutations/task/use-native-task-field-mutation";
import { useUpdateTask } from "@/hooks/mutations/task/use-update-task";
import { useWorkspacePermission } from "@/hooks/use-workspace-permission";
import { parseTaskCalendarDate, toCalendarDayString } from "@/lib/gantt-dates";
import { toast } from "@/lib/toast";
import type Task from "@/types/task";

type TaskStartDatePopoverProps = {
  task: Task;
  children: React.ReactNode;
};

export default function TaskStartDatePopover({
  task,
  children,
}: TaskStartDatePopoverProps) {
  const { t } = useTranslation();
  const nativeMutation = useNativeTaskFieldMutation("startDate");
  const [open, setOpen] = useState(false);
  const { mutateAsync: updateTask } = useUpdateTask({
    refreshProjectTasks: true,
  });
  const { canManageTasks } = useWorkspacePermission();
  const canEdit = canManageTasks();
  const completion = useMemo(
    () => ({ active: false, canEdit: false }),
    [task.id, task.projectId],
  );
  useLayoutEffect(() => {
    completion.active = true;
    return () => {
      completion.active = false;
    };
  }, [completion]);
  useLayoutEffect(() => {
    completion.canEdit = canEdit;
  }, [completion, canEdit]);

  const handleDateChange = async (date: Date | undefined) => {
    const startDate = date ? toCalendarDayString(date) : null;
    if (nativeMutation) {
      if (!completion.active || !completion.canEdit) return;
      nativeMutation.mutate(
        { id: task.id, projectId: task.projectId, startDate },
        {
          onSuccess() {
            if (!completion.active || !completion.canEdit) return;
            toast.success(t("tasks:popover.startDate.updateSuccess"));
            setOpen(false);
          },
          onError() {
            if (!completion.active || !completion.canEdit) return;
            toast.error(
              "Start date could not be confirmed. Review the save status before trying again.",
            );
          },
        },
      );
      return;
    }
    try {
      await updateTask({ ...task, startDate });
      toast.success(t("tasks:popover.startDate.updateSuccess"));
      setOpen(false);
    } catch (error) {
      toast.error(
        error instanceof Error
          ? error.message
          : t("tasks:popover.startDate.updateError"),
      );
    }
  };

  if (!canEdit) return <>{children}</>;

  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger asChild>{children}</PopoverTrigger>
      <PopoverContent className="p-0" align="start">
        <Calendar
          mode="single"
          selected={parseTaskCalendarDate(task.startDate) ?? undefined}
          onSelect={handleDateChange}
          disabled={
            task.dueDate
              ? { after: parseTaskCalendarDate(task.dueDate) ?? undefined }
              : undefined
          }
          className="w-full bg-popover"
        />
        {task.startDate && (
          <div className="pt-2 border-t border-border">
            <Button
              variant="ghost"
              size="sm"
              className="w-full justify-start gap-2 text-muted-foreground hover:text-foreground"
              onClick={() => handleDateChange(undefined)}
            >
              <X className="h-4 w-4" />
              {t("tasks:popover.startDate.clear")}
            </Button>
          </div>
        )}
      </PopoverContent>
    </Popover>
  );
}
