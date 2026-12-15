// @ts-nocheck
import { createFileRoute, useNavigate } from "@tanstack/react-router";
import { ChevronLeft } from "@tasker/icons";
import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import TaskLayout from "@/components/common/task-layout";
import PageTitle from "@/components/page-title";
import TaskDetailsContent from "@/components/task/task-details-content";
import {
  TaskDetailsSkeleton,
  TaskPropertiesSidebarSkeleton,
} from "@/components/task/task-page-skeleton";
import TaskPropertiesSidebar from "@/components/task/task-properties-sidebar";
import { Button } from "@/components/ui/button";
import useGetActivitiesByTaskId from "@/hooks/queries/activity/use-get-activities-by-task-id";
import useGetProject from "@/hooks/queries/project/use-get-project";
import useGetTask from "@/hooks/queries/task/use-get-task";
import { getSharedShikiHighlighter } from "@/lib/shiki-highlighter";

const RETURN_VIEW_KEY = "lia-tasker-return-view";

function readReturnView(): "board" | "list" | "gantt" | "backlog" | "notes" {
  try {
    const raw = sessionStorage.getItem(RETURN_VIEW_KEY);
    if (
      raw === "gantt" ||
      raw === "backlog" ||
      raw === "notes" ||
      raw === "list" ||
      raw === "board"
    ) {
      return raw;
    }
  } catch {
    /* ignore */
  }
  return "board";
}

export const Route = createFileRoute(
  "/_layout/_authenticated/dashboard/workspace/$workspaceId/project/$projectId/task/$taskId_",
)({
  component: RouteComponent,
});

function RouteComponent() {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const { projectId, workspaceId, taskId } = Route.useParams();
  const {
    data: task,
    isLoading: isTaskLoading,
    isError: isTaskError,
  } = useGetTask(taskId);
  const { data: project, isLoading: isProjectLoading } = useGetProject({
    id: projectId,
    workspaceId,
  });
  const { isLoading: isActivitiesLoading } = useGetActivitiesByTaskId(taskId);
  const [isShikiReady, setIsShikiReady] = useState(false);
  useEffect(() => {
    let mounted = true;

    void getSharedShikiHighlighter().then(() => {
      if (!mounted) return;
      setIsShikiReady(true);
    });

    return () => {
      mounted = false;
    };
  }, []);

  const isLoading =
    isTaskLoading || isProjectLoading || isActivitiesLoading || !isShikiReady;

  const goBackToTasks = () => {
    const returnView = readReturnView();
    const path =
      returnView === "gantt"
        ? "/dashboard/workspace/$workspaceId/project/$projectId/gantt"
        : returnView === "backlog"
          ? "/dashboard/workspace/$workspaceId/project/$projectId/backlog"
          : returnView === "notes"
            ? "/dashboard/workspace/$workspaceId/project/$projectId/notes"
            : "/dashboard/workspace/$workspaceId/project/$projectId/board";
    navigate({
      to: path,
      params: { workspaceId, projectId },
    });
  };

  const backLabel =
    readReturnView() === "gantt"
      ? t("tasks:detail.backToGantt", { defaultValue: "Back to Gantt" })
      : readReturnView() === "backlog"
        ? t("tasks:detail.backToBacklog", { defaultValue: "Back to Backlog" })
        : readReturnView() === "notes"
          ? t("tasks:detail.backToNotes", { defaultValue: "Back to Notes" })
          : t("navigation:sidebar.backToBoard", {
              defaultValue: "Back to tasks",
            });

  return (
    <TaskLayout
      taskId={taskId}
      projectId={projectId}
      workspaceId={workspaceId}
      rightSidebar={
        isLoading ? (
          <TaskPropertiesSidebarSkeleton className="h-full w-full lg:w-72 xl:w-80 flex flex-col gap-2" />
        ) : isTaskError || !task ? null : (
          <TaskPropertiesSidebar
            taskId={taskId}
            projectId={projectId}
            workspaceId={workspaceId}
            className="h-full w-full lg:w-72 xl:w-80 flex flex-col gap-2"
          />
        )
      }
    >
      <PageTitle
        title={
          isLoading
            ? t("tasks:common.loadingTask")
            : isTaskError || !task
              ? t("tasks:common.taskNotFound")
              : `${project?.slug}-${task?.number} — ${task?.title}`
        }
        hideAppName
      />
      {/* Always-visible escape hatch — full-page expand previously left users stranded */}
      <div className="sticky top-0 z-20 flex shrink-0 items-center gap-2 border-b border-border bg-background/95 px-3 py-2 backdrop-blur supports-[backdrop-filter]:bg-background/90">
        <Button
          type="button"
          variant="outline"
          size="sm"
          className="gap-1.5"
          onClick={goBackToTasks}
        >
          <ChevronLeft className="size-3.5" />
          {backLabel}
        </Button>
        {!isLoading && task ? (
          <span className="min-w-0 truncate text-xs text-muted-foreground">
            <span className="font-mono font-semibold tabular-nums">
              {project?.slug}-{task.number}
            </span>
            <span className="mx-1.5 text-border">·</span>
            <span className="font-medium text-foreground">{task.title}</span>
          </span>
        ) : null}
      </div>
      {isLoading ? (
        <TaskDetailsSkeleton />
      ) : isTaskError || !task ? (
        <div className="flex h-full flex-col items-center justify-center gap-4 px-4 py-12 text-center">
          <h1 className="text-2xl font-bold">
            {t("tasks:common.taskNotFound")}
          </h1>
          <p className="text-muted-foreground max-w-md">
            {t("tasks:common.taskNotFoundDescription", {
              defaultValue:
                "The task you are looking for does not exist or has been deleted.",
            })}
          </p>
          <Button variant="outline" onClick={goBackToTasks}>
            {backLabel}
          </Button>
        </div>
      ) : (
        <TaskDetailsContent
          taskId={taskId}
          projectId={projectId}
          workspaceId={workspaceId}
          className="mx-auto flex h-full min-h-0 w-full max-w-3xl flex-col gap-2 px-3 pb-16 pt-3 sm:px-4 xl:pb-20 xl:pt-8"
        />
      )}
    </TaskLayout>
  );
}
