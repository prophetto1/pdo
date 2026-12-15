import { useCallback, useEffect, useMemo, useState } from "react";

import TaskDescriptionEditor from "../donor/apps/web/src/components/task/task-description-editor";
import {
  Breadcrumb,
  BreadcrumbItem,
  BreadcrumbList,
  BreadcrumbSeparator,
} from "../donor/apps/web/src/components/ui/breadcrumb";
import { Button } from "../donor/apps/web/src/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "../donor/apps/web/src/components/ui/dialog";
import { Input } from "../donor/apps/web/src/components/ui/input";
import { TaskerRouterProvider } from "./adapters/tasker-router";

export type TaskerNoteComposerSubmitInput = {
  title: string;
  description: string;
};

export type TaskerNoteComposerNote = {
  id: string;
  title: string;
  description: string;
};

export type TaskerNoteComposerModalProps = {
  open: boolean;
  onClose: () => void;
  projectName: string;
  organizationPublicId: string;
  projectPublicId: string;
  /** When set the composer edits this note instead of creating one. */
  note?: TaskerNoteComposerNote | null;
  onSubmit: (input: TaskerNoteComposerSubmitInput) => Promise<void>;
  /** Edit-mode affordance; hidden when absent. */
  onArchive?: (() => Promise<void>) | null;
};

/**
 * Note composer derived from the donor create-task modal: same dialog shell,
 * breadcrumb header, oversized title input, and description editor — without
 * the task-only property chips (status, dates, priority, assignee, labels).
 */
export function TaskerNoteComposerModal({
  open,
  onClose,
  projectName,
  organizationPublicId,
  projectPublicId,
  note = null,
  onSubmit,
  onArchive = null,
}: TaskerNoteComposerModalProps) {
  const isEdit = note !== null;
  const [title, setTitle] = useState("");
  const [description, setDescription] = useState("");
  const [createMore, setCreateMore] = useState(false);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!open) return;
    setTitle(note?.title ?? "");
    setDescription(note?.description ?? "");
    setError(null);
  }, [note, note?.id, open]);

  const routerValue = useMemo(
    () => ({
      params: {
        workspaceId: organizationPublicId,
        projectId: projectPublicId,
      },
      pathname: "",
      search: {},
      // ponytail: inert navigation — note content has no donor routes to
      // reach; wire real navigation if notes ever link into Tasker.
      navigate: () => {},
      surfaceLayout: "dock" as const,
    }),
    [organizationPublicId, projectPublicId],
  );

  const handleClose = useCallback(() => {
    if (pending) return;
    setTitle("");
    setDescription("");
    setCreateMore(false);
    setError(null);
    onClose();
  }, [onClose, pending]);

  const submit = useCallback(async () => {
    if (!title.trim() || pending) return;
    setPending(true);
    setError(null);
    try {
      await onSubmit({ title: title.trim(), description });
      if (!isEdit && createMore) {
        setTitle("");
        setDescription("");
      } else {
        handleClose();
      }
    } catch (submitError) {
      setError(
        submitError instanceof Error
          ? submitError.message
          : "Saving the note failed.",
      );
    } finally {
      setPending(false);
    }
  }, [createMore, description, handleClose, isEdit, onSubmit, pending, title]);

  const handleSubmit = (event: React.FormEvent) => {
    event.preventDefault();
    void submit();
  };

  const handleArchive = useCallback(async () => {
    if (!onArchive || pending) return;
    setPending(true);
    setError(null);
    try {
      await onArchive();
      handleClose();
    } catch (archiveError) {
      setError(
        archiveError instanceof Error
          ? archiveError.message
          : "Archiving the note failed.",
      );
    } finally {
      setPending(false);
    }
  }, [handleClose, onArchive, pending]);

  useEffect(() => {
    if (!open) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if ((event.metaKey || event.ctrlKey) && event.key === "Enter") {
        event.preventDefault();
        void submit();
      }
    };
    document.addEventListener("keydown", onKeyDown);
    return () => document.removeEventListener("keydown", onKeyDown);
  }, [open, submit]);

  return (
    <Dialog open={open} onOpenChange={handleClose}>
      <DialogContent
        className="kaneo-create-task-modal max-w-2xl max-h-[90vh] flex flex-col overflow-hidden"
        data-lia-tasker-note-composer=""
        showCloseButton={false}
      >
        <DialogHeader className="flex-shrink-0">
          <DialogTitle asChild>
            <Breadcrumb>
              <BreadcrumbList>
                <BreadcrumbItem className="text-muted-foreground font-semibold text-sm">
                  {projectName}
                </BreadcrumbItem>
                <BreadcrumbSeparator />
                <BreadcrumbItem className="text-foreground font-medium text-sm">
                  {isEdit ? "Edit note" : "New note"}
                </BreadcrumbItem>
              </BreadcrumbList>
            </Breadcrumb>
          </DialogTitle>
          <DialogDescription className="sr-only">
            {isEdit
              ? "Edit the note title and body."
              : "Create a titled note with a rich-text body."}
          </DialogDescription>
        </DialogHeader>

        <form
          onSubmit={handleSubmit}
          className="flex flex-col flex-1 min-h-0 space-y-6"
        >
          <div className="flex-1 min-h-0 overflow-y-auto space-y-6 px-6">
            <Input
              unstyled
              value={title}
              onChange={(event) => setTitle(event.target.value)}
              autoFocus
              placeholder="Note title"
              className="w-full [&_[data-slot=input]]:h-auto [&_[data-slot=input]]:px-0 [&_[data-slot=input]]:py-3 [&_[data-slot=input]]:text-2xl [&_[data-slot=input]]:leading-tight [&_[data-slot=input]]:font-semibold [&_[data-slot=input]]:tracking-tight [&_[data-slot=input]]:text-foreground [&_[data-slot=input]]:placeholder:text-muted-foreground [&_[data-slot=input]]:outline-none"
              required
            />

            <div className="min-h-[200px]">
              <TaskerRouterProvider value={routerValue}>
                <TaskDescriptionEditor
                  value={description}
                  onChange={setDescription}
                  placeholder="Write the note"
                />
              </TaskerRouterProvider>
            </div>

            {error ? <p className="text-xs text-destructive">{error}</p> : null}
          </div>

          <DialogFooter className="flex-shrink-0 border-t border-border bg-background px-6 py-4">
            <div className="flex items-center gap-3 mr-auto">
              {isEdit && onArchive ? (
                <Button
                  type="button"
                  onClick={() => void handleArchive()}
                  variant="outline"
                  size="sm"
                  disabled={pending}
                  className="border-border text-muted-foreground hover:text-destructive"
                >
                  Archive
                </Button>
              ) : (
                <label className="flex items-center gap-2 text-sm text-muted-foreground cursor-pointer hover:text-foreground transition-colors">
                  <input
                    type="checkbox"
                    checked={createMore}
                    onChange={(event) => setCreateMore(event.target.checked)}
                    className="rounded border-border bg-background text-primary focus:ring-ring focus:ring-offset-0 focus:ring-2 transition-all"
                  />
                  Create more
                </label>
              )}
            </div>

            <Button
              type="button"
              onClick={handleClose}
              variant="outline"
              size="sm"
              disabled={pending}
              className="border-border text-foreground hover:bg-accent"
            >
              Cancel
            </Button>
            <Button
              type="submit"
              disabled={!title.trim() || pending}
              size="sm"
              className="disabled:opacity-50"
            >
              {isEdit ? "Save note" : "Create note"}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

export default TaskerNoteComposerModal;
