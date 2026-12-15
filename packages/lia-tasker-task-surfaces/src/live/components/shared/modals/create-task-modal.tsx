// @ts-nocheck
import {
  CalendarIcon,
  Check,
  Plus,
  Search,
  Tag,
  UserIcon,
  X,
} from "@tasker/icons";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import CommentEditor from "@/components/activity/comment-editor";
import { Avatar, AvatarFallback, AvatarImage } from "@/components/ui/avatar";
import { Badge } from "@/components/ui/badge";
import {
  Breadcrumb,
  BreadcrumbItem,
  BreadcrumbList,
  BreadcrumbSeparator,
} from "@/components/ui/breadcrumb";
import { Button } from "@/components/ui/button";
import { Calendar } from "@/components/ui/calendar";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import {
  Popover,
  PopoverContent,
  PopoverTrigger,
} from "@/components/ui/popover";
import useGetLabelsByWorkspace from "@/hooks/queries/label/use-get-labels-by-workspace";
import useActiveWorkspace from "@/hooks/queries/workspace/use-active-workspace";
import { useGetActiveWorkspaceUsers } from "@/hooks/queries/workspace-users/use-get-active-workspace-users";
import { useWorkspacePermission } from "@/hooks/use-workspace-permission";
import labelColorCatalog from "@/constants/label-colors";
import { cn } from "@/lib/cn";
import { formatDateMedium } from "@/lib/format";
import { getPriorityIcon } from "@/lib/priority";
import useProjectStore from "@/store/project";

import LegacyCreateTaskModal from "../../../../../donor/apps/web/src/components/shared/modals/create-task-modal";
import { useNativeTaskSurface } from "../../../../adapters/native-task-context";
import type { NativeTaskSurface } from "../../../../adapters/native-task-surface";
import { useNativeTaskCreateDraft } from "../../../hooks/use-native-task-create-draft";
import { NativeTaskSaveState } from "../../task/native-task-save-state";

type CreateTaskModalProps = {
  open: boolean;
  onClose: () => void;
  status?: string;
  projectId?: string;
};

type Priority = "no-priority" | "low" | "medium" | "high" | "urgent";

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

type Label = {
  id: string;
  name: string;
  color: string;
  taskId: string | null;
  workspaceId: string;
  createdAt: string;
};

type PopoverStep = "select" | "color";

function NativeCreateTaskModal({
  open,
  onClose,
  status,
  projectId,
  native,
}: CreateTaskModalProps & { native: NativeTaskSurface }) {
  const { t } = useTranslation();
  const { project } = useProjectStore();
  const draft = useNativeTaskCreateDraft({
    native,
    projectId: projectId || native.scope.projectPublicId,
    status,
    untitled: t("common:modals.createTask.untitledTask"),
    onClose,
  });
  const {
    title,
    description,
    priority,
    assigneeId,
    startDate,
    dueDate,
    createMore,
    labels,
  } = draft.values;
  const setTitle = (value: string) => draft.setField("title", value);
  const setDescription = useCallback(
    (value: string) => draft.setField("description", value),
    [draft.setField],
  );
  const setPriority = (value: Priority) => draft.setField("priority", value);
  const setAssigneeId = (value: string) => draft.setField("assigneeId", value);
  const setStartDate = (value: Date | undefined) =>
    draft.setField("startDate", value);
  const setDueDate = (value: Date | undefined) =>
    draft.setField("dueDate", value);
  const setCreateMore = (value: boolean) => draft.setField("createMore", value);
  const setLabels = (value: Label[] | ((labels: Label[]) => Label[])) =>
    draft.setField("labels", value);
  const [labelsOpen, setLabelsOpen] = useState(false);
  const [labelsStep, setLabelsStep] = useState<PopoverStep>("select");
  const [searchValue, replaceSearchValue] = useState("");
  const [selectedColor, setSelectedColor] = useState<LabelColor>("gray");
  const [newLabelName, setNewLabelName] = useState("");
  const [confirmClose, setConfirmClose] = useState(false);
  const searchInputRef = useRef<HTMLInputElement>(null);
  const formRef = useRef<HTMLFormElement>(null);
  const labelDraftRef = useRef({ searchValue, newLabelName });
  labelDraftRef.current = { searchValue, newLabelName };
  const setSearchValue = (value: string) => {
    replaceSearchValue(value);
    draft.touch();
  };
  const { data: workspace } = useActiveWorkspace();
  const { data: workspaceUsers } = useGetActiveWorkspaceUsers(
    native.scope.organizationPublicId,
  );
  const { data: workspaceLabels = [] } = useGetLabelsByWorkspace(
    native.scope.organizationPublicId,
  );
  const { canManageLabels } = useWorkspacePermission();
  const canCreateLabelCapability = canManageLabels();
  const ensureDraftTask = draft.ensureDraftTask;
  const handleClose = () => {
    if (
      draft.revision ||
      draft.taskId ||
      draft.busy ||
      draft.uploads ||
      draft.abandoned
    )
      setConfirmClose(true);
    else draft.close();
  };
  const handleSubmit = (event: React.FormEvent) => {
    event.preventDefault();
    void draft.submit();
  };
  const labelColors = useMemo(() => {
    const labelKeys: Record<LabelColor, string> = {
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
    return labelColorCatalog.map((entry) => {
      const value = entry.value as LabelColor;
      const labelKey = labelKeys[value];
      return {
        value,
        color: entry.color,
        label: t(`common:modals.createTask.labelColors.${labelKey}`),
      };
    });
  }, [t]);
  const filteredLabels = (() => {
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
  })();

  const isCreatingNewLabel =
    searchValue &&
    !workspaceLabels.some(
      (label) => label.name.toLowerCase() === searchValue.toLowerCase(),
    );

  const priorityOptions = useMemo(
    () =>
      (["no-priority", "low", "medium", "high", "urgent"] as const).map(
        (value) => ({
          value,
          label: t(`tasks:priority.${value}`),
        }),
      ),
    [t],
  );

  const selectedPriority = priorityOptions.find((p) => p.value === priority);

  const statusLabel = useMemo(() => {
    if (status) {
      return t(`tasks:status.${status}`);
    }
    return t("tasks:status.to-do");
  }, [status, t]);
  const selectedUser = workspaceUsers?.members?.find(
    (u) => u.userId === assigneeId,
  );

  useEffect(() => {
    if (!labelsOpen || labelsStep !== "select") return;
    const timer = setTimeout(() => searchInputRef.current?.focus(), 100);
    return () => clearTimeout(timer);
  }, [labelsOpen, labelsStep]);
  const resetLabelsPopover = () => {
    setLabelsStep("select");
    replaceSearchValue("");
    setNewLabelName("");
    setSelectedColor("gray");
  };
  const handleLabelsClose = () => {
    setLabelsOpen(false);
    resetLabelsPopover();
  };
  useEffect(() => {
    setLabelsOpen(false);
    resetLabelsPopover();
    setConfirmClose(false);
  }, [draft.editorEpoch]);
  const toggleLabel = (labelName: string) => {
    const label = workspaceLabels.find((value) => value.name === labelName);
    setLabels((previous) =>
      previous.some((value) => value.name === labelName)
        ? previous.filter((value) => value.name !== labelName)
        : label
          ? [...previous, { ...label }]
          : previous,
    );
  };
  const handleCreateNewClick = () => {
    setNewLabelName(searchValue);
    setLabelsStep("color");
    draft.touch();
  };
  const handleColorSelect = async (color: LabelColor) => {
    if (!canCreateLabelCapability || draft.isLabelPending()) return;
    setSelectedColor(color);
    draft.touch();
    const current = draft.capture();
    const pending = { ...labelDraftRef.current };
    const saved = await draft.createWorkspaceLabel(pending.newLabelName, color);
    if (
      saved &&
      current() &&
      pending.newLabelName === labelDraftRef.current.newLabelName &&
      pending.searchValue === labelDraftRef.current.searchValue
    )
      handleLabelsClose();
  };
  const removeLabel = (labelName: string) =>
    setLabels((previous) =>
      previous.filter((value) => value.name !== labelName),
    );
  if (!draft.permitted) return null;
  return (
    <Dialog
      open={open}
      onOpenChange={(nextOpen) => {
        if (!nextOpen) handleClose();
      }}
    >
      <DialogContent
        className="kaneo-create-task-modal max-w-2xl max-h-[90vh] flex flex-col overflow-hidden"
        showCloseButton={false}
      >
        <DialogHeader className="flex-shrink-0">
          <DialogTitle asChild>
            <Breadcrumb aria-label={t("common:modals.createTask.title")}>
              <BreadcrumbList>
                <BreadcrumbItem className="text-muted-foreground font-semibold text-sm">
                  {project?.name?.trim() ||
                    t("common:modals.createTask.breadcrumbTask")}
                </BreadcrumbItem>
                <BreadcrumbSeparator />
                <BreadcrumbItem className="text-foreground font-medium text-sm">
                  {t("common:modals.createTask.title")}
                </BreadcrumbItem>
              </BreadcrumbList>
            </Breadcrumb>
          </DialogTitle>
          <DialogDescription className="sr-only">
            {t("common:modals.createTask.description")}
          </DialogDescription>
        </DialogHeader>

        <form
          ref={formRef}
          onSubmit={handleSubmit}
          onKeyDown={(event) => {
            if ((event.ctrlKey || event.metaKey) && event.key === "Enter") {
              event.preventDefault();
              formRef.current?.requestSubmit();
            }
          }}
          className="flex flex-col flex-1 min-h-0 space-y-6"
        >
          <div className="flex-1 min-h-0 overflow-y-auto space-y-6 px-6">
            <Input
              unstyled
              value={title}
              onChange={(e) => setTitle(e.target.value)}
              autoFocus
              placeholder={t("common:modals.createTask.taskTitlePlaceholder")}
              className="w-full [&_[data-slot=input]]:h-auto [&_[data-slot=input]]:px-0 [&_[data-slot=input]]:py-3 [&_[data-slot=input]]:text-2xl [&_[data-slot=input]]:leading-tight [&_[data-slot=input]]:font-semibold [&_[data-slot=input]]:tracking-tight [&_[data-slot=input]]:text-foreground [&_[data-slot=input]]:placeholder:text-muted-foreground [&_[data-slot=input]]:outline-none"
              required
            />

            <div className="min-h-[200px]">
              <CommentEditor
                key={draft.editorEpoch}
                uploadSurface="description"
                onUploadsPendingChange={draft.onUploadsPendingChange}
                className="[&_.kaneo-comment-editor-content_.ProseMirror]:min-h-[11rem] [&_.kaneo-comment-editor-content_.ProseMirror]:max-h-none [&_.kaneo-comment-editor-content_.ProseMirror]:overflow-visible [&_.kaneo-comment-editor-content_.ProseMirror]:px-0 [&_.kaneo-comment-editor-content_.ProseMirror]:pt-1 [&_.kaneo-comment-editor-content_.ProseMirror]:pb-2"
                value={description}
                onChange={setDescription}
                placeholder={t(
                  "common:modals.createTask.descriptionPlaceholder",
                )}
                taskId={draft.taskId ?? undefined}
                ensureTaskId={ensureDraftTask}
              />
            </div>

            {labels.length > 0 && (
              <div className="flex flex-wrap mb-2">
                {labels.map((label) => (
                  <Badge
                    key={label.name}
                    color={label.color}
                    variant="outline"
                    className="flex items-center gap-1 pl-3 cursor-pointer hover:bg-accent/50 transition-colors"
                    onClick={() => removeLabel(label.name)}
                  >
                    <span
                      className="inline-block w-2 h-2 mr-1.5 rounded-full"
                      style={{
                        backgroundColor:
                          labelColors.find((c) => c.value === label.color)
                            ?.color || "var(--color-neutral-400)",
                      }}
                    />
                    <span className="max-w-20 truncate">{label.name}</span>
                  </Badge>
                ))}
              </div>
            )}

            <div className="flex flex-wrap items-center gap-2 py-2">
              <div className="flex items-center gap-1.5 px-2.5 py-1.5 bg-accent/50 text-foreground rounded-md text-xs font-medium border border-border">
                <div className="w-1.5 h-1.5 bg-foreground rounded-full" />
                {statusLabel}
              </div>

              <Popover>
                <PopoverTrigger asChild>
                  <button
                    type="button"
                    className={cn(
                      "flex items-center gap-1.5 px-2.5 py-1.5 text-xs font-medium rounded-md transition-colors border border-border hover:bg-accent/50",
                      startDate
                        ? "bg-accent/30 text-foreground"
                        : "text-muted-foreground",
                    )}
                  >
                    <CalendarIcon className="w-3.5 h-3.5" />
                    <span>
                      {startDate
                        ? formatDateMedium(startDate)
                        : t("common:modals.createTask.startDate")}
                    </span>
                  </button>
                </PopoverTrigger>
                <PopoverContent className="p-0" align="start">
                  <Calendar
                    mode="single"
                    selected={startDate}
                    onSelect={setStartDate}
                    className="w-full bg-popover"
                  />
                  {startDate && (
                    <div className="p-2 border-t border-border">
                      <Button
                        type="button"
                        variant="outline"
                        size="sm"
                        className="w-full text-xs"
                        onClick={() => setStartDate(undefined)}
                      >
                        {t("common:modals.createTask.clearStartDate")}
                      </Button>
                    </div>
                  )}
                </PopoverContent>
              </Popover>

              <Popover>
                <PopoverTrigger asChild>
                  <button
                    type="button"
                    className={cn(
                      "flex items-center gap-1.5 px-2.5 py-1.5 text-xs font-medium rounded-md transition-colors border border-border hover:bg-accent/50",
                      priority !== "no-priority"
                        ? "bg-accent/30 text-foreground"
                        : "text-muted-foreground",
                    )}
                  >
                    {getPriorityIcon(priority)}
                    <span>
                      {selectedPriority
                        ? selectedPriority.label
                        : t("common:modals.createTask.priority")}
                    </span>
                  </button>
                </PopoverTrigger>
                <PopoverContent className="w-48 p-1" align="start">
                  <div className="space-y-1">
                    {priorityOptions.map((option) => (
                      <button
                        key={option.value}
                        type="button"
                        className="w-full flex items-center gap-2 px-2 py-1.5 text-sm hover:bg-accent/50 text-left transition-colors h-8"
                        onClick={() => setPriority(option.value as Priority)}
                      >
                        {getPriorityIcon(option.value)}
                        <span className="text-sm">{option.label}</span>
                        {priority === option.value && (
                          <Check className="ml-auto h-4 w-4" />
                        )}
                      </button>
                    ))}
                  </div>
                </PopoverContent>
              </Popover>

              <Popover>
                <PopoverTrigger asChild>
                  <button
                    type="button"
                    className={cn(
                      "flex items-center gap-1.5 px-2.5 py-1.5 text-xs font-medium rounded-md transition-colors border border-border hover:bg-accent/50",
                      selectedUser
                        ? "bg-accent/30 text-foreground"
                        : "text-muted-foreground",
                    )}
                  >
                    {selectedUser ? (
                      <>
                        <Avatar className="h-4 w-4">
                          <AvatarImage
                            src={selectedUser?.user?.image ?? ""}
                            alt={selectedUser?.user?.name || ""}
                          />
                          <AvatarFallback className="text-[10px] font-medium border border-border/30">
                            {selectedUser?.user?.name
                              ?.charAt(0)
                              .toUpperCase() || "?"}
                          </AvatarFallback>
                        </Avatar>
                        <span>{selectedUser.user?.name}</span>
                      </>
                    ) : (
                      <>
                        <UserIcon className="w-3.5 h-3.5" />
                        <span>{t("common:modals.createTask.assign")}</span>
                      </>
                    )}
                  </button>
                </PopoverTrigger>
                <PopoverContent className="w-48 p-1" align="start">
                  <div className="space-y-1">
                    <button
                      type="button"
                      className="w-full flex items-center gap-2 px-2 py-1.5 text-sm hover:bg-accent/50 text-left transition-colors h-8"
                      onClick={() => setAssigneeId("")}
                    >
                      <div
                        className="w-6 h-6 rounded-full bg-muted border border-border flex items-center justify-center"
                        title={t(
                          "common:modals.createTask.assignUnassignedTitle",
                        )}
                      >
                        <span className="text-[10px] font-medium text-muted-foreground">
                          ?
                        </span>
                      </div>
                      <span className="text-sm">
                        {t("common:modals.createTask.assignUnassigned")}
                      </span>
                      {!assigneeId && <Check className="ml-auto h-4 w-4" />}
                    </button>
                    {workspaceUsers?.members?.map((member) => (
                      <button
                        key={member.userId}
                        type="button"
                        className="w-full flex items-center gap-2 px-2 py-1.5 text-sm hover:bg-accent/50 text-left transition-colors h-8"
                        onClick={() => setAssigneeId(member.userId || "")}
                      >
                        <Avatar className="h-6 w-6">
                          <AvatarImage
                            src={member?.user?.image ?? ""}
                            alt={member?.user?.name || ""}
                          />
                          <AvatarFallback className="text-xs font-medium border border-border/30">
                            {member?.user?.name?.charAt(0).toUpperCase() || "?"}
                          </AvatarFallback>
                        </Avatar>
                        <span className="text-sm">{member?.user?.name}</span>
                        {assigneeId === member.userId && (
                          <Check className="ml-auto h-4 w-4" />
                        )}
                      </button>
                    ))}
                  </div>
                </PopoverContent>
              </Popover>

              <Popover>
                <PopoverTrigger asChild>
                  <button
                    type="button"
                    className={cn(
                      "flex items-center gap-1.5 px-2.5 py-1.5 text-xs font-medium rounded-md transition-colors border border-border hover:bg-accent/50",
                      dueDate
                        ? "bg-accent/30 text-foreground"
                        : "text-muted-foreground",
                    )}
                  >
                    <CalendarIcon className="w-3.5 h-3.5" />
                    <span>
                      {dueDate
                        ? formatDateMedium(dueDate)
                        : t("common:modals.createTask.dueDate")}
                    </span>
                  </button>
                </PopoverTrigger>
                <PopoverContent className="p-0" align="start">
                  <Calendar
                    mode="single"
                    selected={dueDate}
                    onSelect={setDueDate}
                    className="w-full bg-popover"
                  />
                  {dueDate && (
                    <div className="p-2 border-t border-border">
                      <Button
                        type="button"
                        variant="outline"
                        size="sm"
                        className="w-full text-xs"
                        onClick={() => setDueDate(undefined)}
                      >
                        {t("common:modals.createTask.clearDueDate")}
                      </Button>
                    </div>
                  )}
                </PopoverContent>
              </Popover>

              <Popover open={labelsOpen} onOpenChange={setLabelsOpen}>
                <PopoverTrigger asChild>
                  <button
                    type="button"
                    className={cn(
                      "flex items-center gap-1.5 px-2.5 py-1.5 text-xs font-medium rounded-md transition-colors border border-border hover:bg-accent/50",
                      labels.length > 0
                        ? "bg-accent/30 text-foreground"
                        : "text-muted-foreground",
                    )}
                  >
                    <Tag className="w-3.5 h-3.5" />
                    <span>{t("common:modals.createTask.labels")}</span>
                  </button>
                </PopoverTrigger>
                <PopoverContent className="p-0" align="start">
                  {labelsStep === "select" && (
                    <div className="w-auto">
                      <div className="flex items-center gap-2 p-2 border-b border-border">
                        <Search className="w-3 h-3 text-muted-foreground" />
                        <input
                          ref={searchInputRef}
                          value={searchValue}
                          onChange={(e) => setSearchValue(e.target.value)}
                          placeholder={t(
                            "common:modals.createTask.searchLabels",
                          )}
                          className="w-full bg-transparent border-none text-foreground text-xs focus:outline-none placeholder:text-muted-foreground"
                        />
                      </div>

                      <div className="py-1">
                        {filteredLabels.length === 0 &&
                          searchValue.length === 0 && (
                            <span className="text-xs text-muted-foreground px-2">
                              {t("common:modals.createTask.noLabelsFound")}
                            </span>
                          )}
                        {filteredLabels.map((label) => (
                          <button
                            key={label.id}
                            type="button"
                            className="w-full flex items-center gap-2 px-2 py-1.5 text-xs hover:bg-accent/50 text-left"
                            onClick={() => toggleLabel(label.name)}
                          >
                            <div className="flex-shrink-0 w-3 flex justify-center">
                              {labels.some((l) => l.name === label.name) && (
                                <Check className="w-3 h-3" />
                              )}
                            </div>
                            <span
                              className="w-2 h-2 rounded-full flex-shrink-0"
                              style={{
                                backgroundColor:
                                  labelColors.find(
                                    (c) => c.value === label.color,
                                  )?.color || "var(--color-neutral-400)",
                              }}
                            />
                            <span className="max-w-20 truncate">
                              {label.name}
                            </span>
                          </button>
                        ))}

                        {canCreateLabelCapability &&
                          isCreatingNewLabel &&
                          filteredLabels.length > 0 && (
                            <div className="border-t border-border my-1" />
                          )}
                        {canCreateLabelCapability && isCreatingNewLabel && (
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
                                  labelColors.find(
                                    (c) => c.value === selectedColor,
                                  )?.color || "var(--color-neutral-400)",
                              }}
                            />
                            <span className="truncate">
                              {t("common:modals.createTask.createLabel", {
                                name: searchValue,
                              })}
                            </span>
                          </button>
                        )}
                      </div>
                    </div>
                  )}
                  {labelsStep === "color" && (
                    <div className="w-auto">
                      <div className="flex items-center justify-between p-2 border-b border-border">
                        <span className="text-xs font-medium">
                          {t("common:modals.createTask.chooseColor")}
                        </span>
                        <button
                          type="button"
                          onClick={() => setLabelsStep("select")}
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
                            disabled={draft.labelsPending > 0}
                            className={cn(
                              "w-full flex items-center gap-2 px-2 py-1.5 text-xs hover:bg-accent/50 text-left",
                              selectedColor === color.value && "bg-accent/30",
                            )}
                            onClick={() =>
                              handleColorSelect(color.value as LabelColor)
                            }
                          >
                            <span
                              className="w-2 h-2 rounded-full flex-shrink-0"
                              style={{ backgroundColor: color.color }}
                            />
                            <span className="truncate">{color.label}</span>
                            {selectedColor === color.value && (
                              <Check className="w-3 h-3 ml-auto" />
                            )}
                          </button>
                        ))}
                      </div>
                    </div>
                  )}
                </PopoverContent>
              </Popover>
            </div>
          </div>

          <div
            className="shrink-0 max-h-[30vh] overflow-y-auto px-6 text-sm"
            data-native-create-save-state=""
          >
            {draft.message && (
              <p role="status" className="py-2">
                {draft.message}
              </p>
            )}
            {draft.uploads > 0 && (
              <p role="status">
                Uploading files. Save when the uploads finish.
              </p>
            )}
            {draft.labelsPending > 0 && (
              <p role="status">
                Creating the label. Save when label creation finishes.
              </p>
            )}
            <NativeTaskSaveState />
            {confirmClose && (
              <div role="alert" className="space-y-2 border-t py-3">
                <p>
                  Close without saving your remaining changes? Any saved task
                  and uploaded Project Assets remain. Unsaved description
                  changes, including new attachment links, will not be saved.
                  Closing does not cancel or undo a save.
                </p>
                <div className="flex gap-2">
                  <Button
                    type="button"
                    variant="outline"
                    size="sm"
                    onClick={() => setConfirmClose(false)}
                  >
                    Keep editing
                  </Button>
                  <Button
                    type="button"
                    variant="outline"
                    size="sm"
                    onClick={draft.close}
                  >
                    Close without saving
                  </Button>
                </div>
              </div>
            )}
          </div>
          <DialogFooter className="flex-shrink-0 border-t border-border bg-background px-6 py-4">
            <div className="flex items-center gap-3 mr-auto">
              <label className="flex items-center gap-2 text-sm text-muted-foreground cursor-pointer hover:text-foreground transition-colors">
                <input
                  type="checkbox"
                  checked={createMore}
                  onChange={(e) => setCreateMore(e.target.checked)}
                  className="rounded border-border bg-background text-primary focus:ring-ring focus:ring-offset-0 focus:ring-2 transition-all"
                />
                {t("common:modals.createTask.createMore")}
              </label>
            </div>

            <Button
              type="button"
              onClick={handleClose}
              variant="outline"
              size="sm"
              className="border-border text-foreground hover:bg-accent"
            >
              {t("common:actions.cancel")}
            </Button>
            <Button
              type="submit"
              disabled={!title.trim() || draft.blocked}
              size="sm"
              className="disabled:opacity-50"
            >
              {draft.taskId
                ? "Save task"
                : t("common:modals.createTask.createButton")}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

// Reader identity is shared by sibling command consumers; key by the capability object.
const capabilityKeys = new WeakMap<NativeTaskSurface, number>();
let nextCapabilityKey = 0;
export default function CreateTaskModal(props: CreateTaskModalProps) {
  const native = useNativeTaskSurface();
  if (!native) return <LegacyCreateTaskModal {...props} />;
  if (!props.open) return null;
  let key = capabilityKeys.get(native);
  if (key === undefined) {
    key = ++nextCapabilityKey;
    capabilityKeys.set(native, key);
  }
  return (
    <NativeCreateTaskModal
      key={`${key}:${props.projectId ?? native.scope.projectPublicId}:${props.status ?? "to-do"}`}
      {...props}
      native={native}
    />
  );
}
