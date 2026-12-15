// @ts-nocheck
import { useQueryClient } from "@tanstack/react-query";
import { Check, Pencil, Plus, Search, Trash2, X } from "@tasker/icons";
import { useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import labelCatalog from "@/i18n/en-US.json";
import { Input } from "@/components/ui/input";
import {
  Popover,
  PopoverContent,
  PopoverTrigger,
} from "@/components/ui/popover";
import useCreateLabel from "@/hooks/mutations/label/use-create-label";
import useDeleteLabel from "@/hooks/mutations/label/use-delete-label";
import useUpdateLabel from "@/hooks/mutations/label/use-update-label";
import useGetLabelsByTask from "@/hooks/queries/label/use-get-labels-by-task";
import useGetLabelsByWorkspace from "@/hooks/queries/label/use-get-labels-by-workspace";
import { useWorkspacePermission } from "@/hooks/use-workspace-permission";
import labelColorCatalog from "@/constants/label-colors";
import { cn } from "@/lib/cn";
import { toast } from "@/lib/toast";
import type Task from "@/types/task";

const labelColorKeys: Record<string, string> = {
  gray: "stone",
  "dark-gray": "slate",
  purple: "lavender",
  teal: "sage",
  green: "forest",
  yellow: "amber",
  orange: "terracotta",
  pink: "rose",
  red: "crimson",
};

const labelColors = labelColorCatalog.map((entry) => ({
  value: entry.value,
  key: labelColorKeys[entry.value] ?? entry.value,
  color: entry.color,
}));

const labelEditMessages = labelCatalog.tasks.popover.labels;

type LabelColor =
  | "gray"
  | "dark-gray"
  | "purple"
  | "teal"
  | "green"
  | "yellow"
  | "orange"
  | "pink"
  | "red";

type TaskLabelsPopoverProps = {
  task: Task;
  workspaceId: string;
  children: React.ReactNode;
  triggerNativeButton?: boolean;
};

type PopoverStep = "select" | "color" | "edit" | "confirmDelete";

export default function TaskLabelsPopover({
  task,
  workspaceId,
  children,
  triggerNativeButton = true,
}: TaskLabelsPopoverProps) {
  const { t } = useTranslation();
  const tLabelEdit = (
    key: keyof typeof labelEditMessages,
    values: Record<string, string> = {},
  ) =>
    t(`tasks:popover.labels.${key}`, {
      defaultValue: labelEditMessages[key],
      ...values,
    });
  const [open, setOpen] = useState(false);
  const [step, setStep] = useState<PopoverStep>("select");
  const [searchValue, setSearchValue] = useState("");
  const [selectedColor, setSelectedColor] = useState<LabelColor>("gray");
  const [newLabelName, setNewLabelName] = useState("");
  const [editingLabel, setEditingLabel] = useState<{
    id: string;
    name: string;
    color: string;
    workspaceId: string;
  } | null>(null);
  const [editName, setEditName] = useState("");

  const searchInputRef = useRef<HTMLInputElement>(null);
  const queryClient = useQueryClient();

  const { mutateAsync: createLabel } = useCreateLabel();
  const { mutateAsync: deleteLabel } = useDeleteLabel();
  const { mutateAsync: updateLabel } = useUpdateLabel();
  // Attaching/removing labels from a task is a task mutation; creating a new
  // workspace label needs the label capability. We gate the popover trigger
  // on whichever is required: any flow needs at least task-edit since the
  // result lives on the task.
  const { canManageTasks, canManageLabels } = useWorkspacePermission();
  const canEdit = canManageTasks();
  const canCreateLabels = canManageLabels();

  const { data: taskLabels = [] } = useGetLabelsByTask(task.id);
  const { data: workspaceLabels = [] } = useGetLabelsByWorkspace(workspaceId);

  const taskLabelNames = useMemo(
    () => taskLabels.map((label) => label.name),
    [taskLabels],
  );

  const filteredLabels = useMemo(() => {
    const searchFiltered = workspaceLabels.filter((label) =>
      label.name.toLowerCase().includes(searchValue.toLowerCase()),
    );

    const labelMap = new Map<string, (typeof workspaceLabels)[0]>();
    for (const label of searchFiltered) {
      const existing = labelMap.get(label.name);
      if (!existing || (label.taskId === null && existing.taskId !== null)) {
        labelMap.set(label.name, label);
      }
    }

    return Array.from(labelMap.values());
  }, [workspaceLabels, searchValue]);

  const isCreatingNewLabel = useMemo(
    () =>
      searchValue &&
      !workspaceLabels.some(
        (label) => label.name.toLowerCase() === searchValue.toLowerCase(),
      ),
    [workspaceLabels, searchValue],
  );

  useEffect(() => {
    if (open && step === "select" && searchInputRef.current) {
      setTimeout(() => searchInputRef.current?.focus(), 100);
    }
  }, [open, step]);

  const resetPopover = () => {
    setStep("select");
    setSearchValue("");
    setNewLabelName("");
    setSelectedColor("gray");
    setEditingLabel(null);
    setEditName("");
  };

  const handleClose = () => {
    setOpen(false);
    setTimeout(resetPopover, 200);
  };

  const handleToggleLabel = async (labelId: string) => {
    try {
      const workspaceLabel = workspaceLabels.find((l) => l.id === labelId);
      if (!workspaceLabel) return;

      const isCurrentlyAssigned = taskLabelNames.includes(workspaceLabel.name);

      if (isCurrentlyAssigned) {
        // Remove label from task - find by name since IDs are different
        const taskLabel = taskLabels.find(
          (l) => l.name === workspaceLabel.name,
        );
        if (taskLabel?.id) {
          await deleteLabel({ id: taskLabel.id });
          toast.success(t("tasks:popover.labels.removeSuccess"));
        }
      } else {
        // Add label to task
        await createLabel({
          name: workspaceLabel.name,
          color: workspaceLabel.color as LabelColor,
          taskId: task.id,
          workspaceId,
        });
        toast.success(t("tasks:popover.labels.addSuccess"));
      }

      await queryClient.invalidateQueries({
        queryKey: ["tasks", task.projectId],
      });
    } catch (error) {
      toast.error(
        error instanceof Error
          ? error.message
          : t("tasks:popover.labels.updateError"),
      );
    }
  };

  const handleCreateNewClick = () => {
    setNewLabelName(searchValue);
    setStep("color");
  };

  const handleEditClick = (labelId: string) => {
    const workspaceLabel = workspaceLabels.find((l) => l.id === labelId);
    if (!workspaceLabel) return;
    setEditingLabel({
      id: workspaceLabel.id,
      name: workspaceLabel.name,
      color: workspaceLabel.color,
      workspaceId,
    });
    setEditName(workspaceLabel.name);
    setSelectedColor(workspaceLabel.color as LabelColor);
    setStep("edit");
  };

  const handleEditSave = async () => {
    if (!editingLabel || !editName.trim()) return;

    try {
      await updateLabel({
        id: editingLabel.id,
        name: editName.trim(),
        color: selectedColor as string,
        workspaceId: editingLabel.workspaceId,
      });
      await queryClient.invalidateQueries({
        queryKey: ["tasks", task.projectId],
      });
      toast.success(tLabelEdit("updateSuccess"));
      handleClose();
    } catch (error) {
      toast.error(
        error instanceof Error
          ? error.message
          : t("tasks:popover.labels.updateError"),
      );
    }
  };

  const handleDeleteWorkspaceLabel = async () => {
    if (!editingLabel) return;

    try {
      // taskId null → deletes the workspace label and every task copy.
      await deleteLabel({ id: editingLabel.id });
      await queryClient.invalidateQueries({
        queryKey: ["tasks", task.projectId],
      });
      toast.success(tLabelEdit("deleteSuccess"));
      handleClose();
    } catch (error) {
      toast.error(
        error instanceof Error
          ? error.message
          : t("tasks:popover.labels.updateError"),
      );
    }
  };

  const handleColorSelect = async (color: LabelColor) => {
    setSelectedColor(color);

    // Create the label immediately
    if (!newLabelName.trim()) return;

    try {
      // First create the label in the workspace
      await createLabel({
        name: newLabelName.trim(),
        color: color,
        workspaceId,
      });

      // Then assign it to the task
      await createLabel({
        name: newLabelName.trim(),
        color: color,
        taskId: task.id,
        workspaceId,
      });

      await queryClient.invalidateQueries({
        queryKey: ["tasks", task.projectId],
      });

      toast.success(t("tasks:popover.labels.createSuccess"));
      handleClose();
    } catch (error) {
      toast.error(
        error instanceof Error
          ? error.message
          : t("tasks:popover.labels.createError"),
      );
    }
  };

  const renderSelectStep = () => (
    <div className="w-auto">
      <div className="flex items-center gap-2 p-2 border-b border-border">
        <Search className="w-3 h-3 text-muted-foreground" />
        <Input
          ref={searchInputRef}
          value={searchValue}
          onChange={(e) => setSearchValue(e.target.value)}
          placeholder={t("tasks:popover.labels.searchPlaceholder")}
          className="border-none p-0 h-auto focus-visible:ring-0 shadow-none !bg-transparent"
        />
      </div>

      <div className="py-1">
        {filteredLabels.length === 0 && searchValue.length === 0 && (
          <span className="text-xs text-muted-foreground px-2">
            {t("tasks:popover.labels.empty")}
          </span>
        )}
        {filteredLabels.map((label) => (
          <div
            className="group/labelrow flex w-full items-center px-2 py-1.5 text-xs hover:bg-accent/50 text-left"
            key={label.id}
          >
            <button
              type="button"
              className="flex min-w-0 flex-1 items-center gap-2"
              onClick={() => handleToggleLabel(label.id)}
            >
              <div className="flex-shrink-0 w-3 flex justify-center">
                {taskLabelNames.includes(label.name) && (
                  <Check className="w-3 h-3" />
                )}
              </div>
              <span
                className="w-2 h-2 rounded-full flex-shrink-0"
                style={{
                  backgroundColor:
                    labelColors.find((c) => c.value === label.color)?.color ||
                    "var(--color-neutral-400)",
                }}
              />
              <span className="max-w-20 truncate">{label.name}</span>
            </button>
            {canCreateLabels && label.taskId === null && (
              <button
                type="button"
                aria-label={tLabelEdit("editAriaLabel", {
                  name: label.name,
                })}
                className="ml-auto hidden h-4 w-4 flex-shrink-0 items-center justify-center rounded hover:bg-accent group-hover/labelrow:flex"
                onClick={() => handleEditClick(label.id)}
              >
                <Pencil className="h-3 w-3 text-muted-foreground" />
              </button>
            )}
          </div>
        ))}

        {canCreateLabels && isCreatingNewLabel && filteredLabels.length > 0 && (
          <div className="border-t border-border my-1" />
        )}
        {canCreateLabels && isCreatingNewLabel && (
          <button
            type="button"
            className="w-full flex items-center gap-2 px-2 py-1.5 text-xs hover:bg-accent/50 text-left"
            onClick={handleCreateNewClick}
          >
            <div className="flex-shrink-0 w-3 flex justify-center">
              <Plus className="w-3 h-3" />
            </div>
            <span
              className="w-2 h-2 rounded-full flex-shrink-0"
              style={{
                backgroundColor:
                  labelColors.find((c) => c.value === selectedColor)?.color ||
                  "var(--color-neutral-400)",
              }}
            />
            <span className="truncate">
              {t("tasks:popover.labels.create", { name: searchValue })}
            </span>
          </button>
        )}
      </div>
    </div>
  );

  const renderColorStep = () => (
    <div className="w-auto">
      <div className="flex items-center justify-between p-2 border-b border-border">
        <span className="text-xs font-medium">
          {editingLabel
            ? tLabelEdit("recolorTitle", {
                name: editingLabel.name,
              })
            : t("tasks:popover.labels.chooseColor")}
        </span>
        <button
          type="button"
          onClick={() => setStep("select")}
          className="w-4 h-4 flex items-center justify-center hover:bg-accent/50 rounded"
        >
          <X className="h-3 w-3" />
        </button>
      </div>

      <div className="py-1">
        {labelColors.map((color) => (
          <button
            key={color.value}
            type="button"
            className={cn(
              "w-full flex items-center gap-2 px-2 py-1.5 text-xs hover:bg-accent/50 text-left",
              selectedColor === color.value && "bg-accent/30",
            )}
            onClick={() => {
              if (editingLabel) {
                setSelectedColor(color.value as LabelColor);
                void handleEditSave();
                return;
              }
              void handleColorSelect(color.value as LabelColor);
            }}
          >
            <span
              className="w-2 h-2 rounded-full flex-shrink-0"
              style={{ backgroundColor: color.color }}
            />
            <span className="truncate">
              {t(`tasks:popover.labels.colors.${color.key}`)}
            </span>
            {selectedColor === color.value && (
              <Check className="w-3 h-3 ml-auto" />
            )}
          </button>
        ))}
      </div>
    </div>
  );

  const renderEditStep = () => (
    <div className="w-auto">
      <div className="flex items-center justify-between p-2 border-b border-border">
        <span className="text-xs font-medium">
          {tLabelEdit("editTitle")}
        </span>
        <button
          type="button"
          onClick={() => setStep("select")}
          className="w-4 h-4 flex items-center justify-center hover:bg-accent/50 rounded"
        >
          <X className="h-3 w-3" />
        </button>
      </div>

      <div className="space-y-2 p-2">
        <Input
          autoFocus
          value={editName}
          onChange={(e) => setEditName(e.target.value)}
          placeholder={t("tasks:popover.labels.searchPlaceholder")}
          className="h-7 text-xs"
        />
        <div className="flex items-center justify-between gap-1">
          <button
            type="button"
            className="flex items-center gap-1.5 rounded px-1.5 py-1 text-xs hover:bg-accent/50"
            onClick={() => setStep("color")}
          >
            <span
              className="w-2 h-2 rounded-full flex-shrink-0"
              style={{
                backgroundColor:
                  labelColors.find((c) => c.value === selectedColor)?.color ||
                  "var(--color-neutral-400)",
              }}
            />
            {tLabelEdit("changeColor")}
          </button>
          <div className="flex items-center gap-1">
            <button
              type="button"
              className="flex items-center gap-1 rounded px-1.5 py-1 text-xs text-destructive hover:bg-destructive/10"
              onClick={() => setStep("confirmDelete")}
            >
              <Trash2 className="h-3 w-3" />
              {tLabelEdit("delete")}
            </button>
            <button
              type="button"
              className="flex items-center gap-1 rounded px-1.5 py-1 text-xs font-medium text-primary hover:bg-accent/50 disabled:opacity-50"
              disabled={!editName.trim()}
              onClick={() => void handleEditSave()}
            >
              <Check className="h-3 w-3" />
              {tLabelEdit("save")}
            </button>
          </div>
        </div>
      </div>
    </div>
  );

  const renderConfirmDeleteStep = () => (
    <div className="w-auto">
      <div className="flex items-center justify-between p-2 border-b border-border">
        <span className="text-xs font-medium">
          {tLabelEdit("deleteTitle")}
        </span>
        <button
          type="button"
          onClick={() => setStep("edit")}
          className="w-4 h-4 flex items-center justify-center hover:bg-accent/50 rounded"
        >
          <X className="h-3 w-3" />
        </button>
      </div>
      <div className="space-y-2 p-2">
        <p className="text-xs text-muted-foreground">
          {tLabelEdit("deleteWarning", {
            name: editingLabel?.name ?? "",
          })}
        </p>
        <div className="flex items-center justify-end gap-1">
          <button
            type="button"
            className="rounded px-2 py-1 text-xs hover:bg-accent/50"
            onClick={() => setStep("edit")}
          >
            {tLabelEdit("cancel")}
          </button>
          <button
            type="button"
            className="rounded px-2 py-1 text-xs font-medium text-destructive hover:bg-destructive/10"
            onClick={() => void handleDeleteWorkspaceLabel()}
          >
            {tLabelEdit("delete")}
          </button>
        </div>
      </div>
    </div>
  );

  // No task-edit permission → no label changes at all. The trigger renders
  // as a plain element so users still see the existing labels.
  if (!canEdit) return <>{children}</>;

  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger asChild nativeButton={triggerNativeButton}>
        {children}
      </PopoverTrigger>
      <PopoverContent className="p-0" align="start">
        {step === "select" && renderSelectStep()}
        {step === "color" && renderColorStep()}
        {step === "edit" && renderEditStep()}
        {step === "confirmDelete" && renderConfirmDeleteStep()}
      </PopoverContent>
    </Popover>
  );
}
