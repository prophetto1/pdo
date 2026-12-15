// @ts-nocheck
import { useNavigate } from "@tanstack/react-router";
import { ArrowUpRight, ChevronDown, ChevronRight } from "@tasker/icons";
import { useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import Activity from "@/components/activity";
import CommentInput from "@/components/activity/comment-input";
import { isCommentActivity } from "@/components/activity/utils";
import { ExternalLinksAccordion } from "@/components/external-links/external-links-accordion";
import useAuth from "@/components/providers/auth-provider/hooks/use-auth";
import {
  Collapsible,
  CollapsibleContent,
  CollapsibleTrigger,
} from "@/components/ui/collapsible";
import { Timeline } from "@/components/ui/timeline";
import useGetActivitiesByTaskId from "@/hooks/queries/activity/use-get-activities-by-task-id";
import useExternalLinks from "@/hooks/queries/external-link/use-external-links";
import useGetProject from "@/hooks/queries/project/use-get-project";
import useGetTask from "@/hooks/queries/task/use-get-task";
import useGetTaskRelations from "@/hooks/queries/task-relation/use-get-task-relations";
import type { ExternalLink } from "@/types/external-link";
import TaskDescription from "@/components/task/task-description";
import TaskRelations from "@/components/task/task-relations";
import TaskSubtasks from "@/components/task/task-subtasks";
import TaskTitle from "@/components/task/task-title";
import { useNativeTaskSurface } from "../../../adapters/native-task-context";
import { NativeTaskQueryNotice } from "./native-task-read-state";
import { useWorkspacePermission } from "../../hooks/use-workspace-permission";

type TaskDetailsContentProps = {
  taskId: string | undefined;
  projectId: string;
  workspaceId: string;
  className?: string;
  /** Header already shows slug-number + title (floating Gantt inspector). */
  hideIdentityHeader?: boolean;
};

export default function TaskDetailsContent({
  taskId,
  projectId,
  workspaceId,
  className,
  hideIdentityHeader = false,
}: TaskDetailsContentProps) {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const { data: task } = useGetTask(taskId ?? "");
  const { data: project } = useGetProject({ id: projectId, workspaceId });
  const native = useNativeTaskSurface();
  const activityQuery = useGetActivitiesByTaskId(taskId ?? "");
  const activities = activityQuery.data ?? [];
  const activityConfirmed = !native || activityQuery.data !== undefined;
  const { data: externalLinks = [], isLoading: isLoadingExternalLinks } =
    useExternalLinks(taskId ?? "");
  const { data: relations = [] } = useGetTaskRelations(taskId ?? "");
  const { user } = useAuth();
  const { canManageTasks } = useWorkspacePermission();
  // System history (status/priority/assignee/…) stays closed unless the user
  // opens it. Comments stay primary under Relations — donor dump was a port bug.
  const [historyOpen, setHistoryOpen] = useState(false);

  const parentRelation = relations.find(
    (rel) => rel.relationType === "subtask" && rel.targetTaskId === taskId,
  );
  const parentTask = parentRelation?.sourceTask;

  const commentActivities = useMemo(
    () => activities.filter((activity) => isCommentActivity(activity)),
    [activities],
  );
  const historyActivities = useMemo(
    () => activities.filter((activity) => !isCommentActivity(activity)),
    [activities],
  );

  if (!taskId) return null;

  return (
    <div className={`${className} gap-4`}>
      <div className="flex flex-col gap-2.5">
        {parentTask && (
          <button
            type="button"
            className="flex items-center gap-1 text-xs text-muted-foreground hover:text-foreground transition-colors w-fit"
            onClick={() =>
              navigate({
                to: "/dashboard/workspace/$workspaceId/project/$projectId/task/$taskId",
                params: {
                  workspaceId,
                  projectId,
                  taskId: parentTask.id,
                },
              })
            }
          >
            <ArrowUpRight className="size-3" />
            <span>
              {t("tasks:detail.subtaskOf")}{" "}
              <span className="font-medium">{parentTask.title}</span>
            </span>
          </button>
        )}
        {!hideIdentityHeader ? (
          <>
            <p className="text-xs font-semibold text-foreground/70">
              {project?.slug}-{task?.number}
            </p>
            <TaskTitle taskId={taskId} />
          </>
        ) : null}
        <TaskDescription taskId={taskId} />
      </div>
      {!isLoadingExternalLinks && externalLinks.length > 0 && (
        <div className="mt-4">
          <ExternalLinksAccordion
            externalLinks={externalLinks as ExternalLink[]}
            isLoading={isLoadingExternalLinks}
          />
        </div>
      )}
      <div className="mt-4">
        <TaskSubtasks
          taskId={taskId}
          projectId={projectId}
          workspaceId={workspaceId}
        />
      </div>
      <div className="mt-2">
        <TaskRelations
          taskId={taskId}
          projectId={projectId}
          workspaceId={workspaceId}
        />
      </div>
      <span className="text-sm font-medium text-muted-foreground h-[1px] bg-border w-full block shrink-0" />
      <div className="flex flex-col gap-4">
        <h2 className="text-md font-semibold">{t("tasks:detail.comments")}</h2>
        {user?.id && canManageTasks() && taskId && <CommentInput taskId={taskId} />}
        {native ? (
          <NativeTaskQueryNotice label="Activity" query={activityQuery} />
        ) : null}
        {commentActivities.length > 0 ? (
          <Timeline>
            {commentActivities.map((activity, index) => (
              <Activity
                key={activity.id}
                activity={activity}
                step={commentActivities.length - index}
                showConnector={false}
              />
            ))}
          </Timeline>
        ) : activityConfirmed ? (
          <p className="text-sm font-medium text-muted-foreground">
            {t("tasks:detail.noComments")}
          </p>
        ) : null}

        {historyActivities.length > 0 && (
          <Collapsible
            open={historyOpen}
            onOpenChange={setHistoryOpen}
            className="w-full"
          >
            <CollapsibleTrigger asChild>
              <button
                type="button"
                className="flex items-center gap-1 text-sm text-muted-foreground transition-colors hover:text-foreground"
                data-task-history-toggle=""
              >
                {historyOpen ? (
                  <ChevronDown className="size-4 shrink-0" />
                ) : (
                  <ChevronRight className="size-4 shrink-0" />
                )}
                <span>
                  {t("tasks:detail.history")}
                  <span className="ml-1.5 text-xs tabular-nums text-muted-foreground/80">
                    {t("tasks:detail.historyCount", {
                      count: historyActivities.length,
                    })}
                  </span>
                </span>
              </button>
            </CollapsibleTrigger>
            <CollapsibleContent className="mt-3">
              <Timeline>
                {historyActivities.map((activity, index) => {
                  const nextActivity = historyActivities[index + 1];
                  const showConnector = Boolean(nextActivity);

                  return (
                    <Activity
                      key={activity.id}
                      activity={activity}
                      step={historyActivities.length - index}
                      showConnector={showConnector}
                    />
                  );
                })}
              </Timeline>
            </CollapsibleContent>
          </Collapsible>
        )}
      </div>
    </div>
  );
}
