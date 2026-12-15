// @ts-nocheck
import {
  useLocation,
  useNavigate,
  useTaskerSurfaceLayout,
} from "@tanstack/react-router";
import {
  Calendar,
  CalendarDays,
  SquareKanban,
  SquircleDashed,
} from "@tasker/icons";
import { type ReactNode, useState } from "react";
import MobileProjectNav from "@/components/common/header/mobile-project-nav";
import ProjectCrumbSelect from "@/components/common/header/project-crumb-select";
import WorkspaceCrumbSelect from "@/components/common/header/workspace-crumb-select";
import Layout from "@/components/common/layout";
import CreateProjectModal from "@/components/shared/modals/create-project-modal";
import { KbdSequence } from "@/components/ui/kbd";
import { SidebarTrigger } from "@/components/ui/sidebar";
import {
  ToggleGroup,
  ToggleGroupItem,
} from "@/components/ui/toggle-group";
import {
  Tooltip,
  TooltipContent,
  TooltipProvider,
  TooltipTrigger,
} from "@/components/ui/tooltip";
import { shortcuts } from "../../constants/shortcuts";
import useGetProject from "@/hooks/queries/project/use-get-project";
import { useProjectWebSocket } from "@/hooks/use-project-websocket";
import { cn } from "@/lib/cn";

type ProjectLayoutProps = {
  projectId: string;
  workspaceId: string;
  headerActions?: ReactNode;
  children: ReactNode;
  showViewSwitcher?: boolean;
  activeView?: "backlog" | "board" | "calendar" | "gantt";
};

export default function ProjectLayout({
  projectId,
  workspaceId,
  headerActions,
  children,
  showViewSwitcher = true,
  activeView,
}: ProjectLayoutProps) {
  const navigate = useNavigate();
  const location = useLocation();
  const compactDock = useTaskerSurfaceLayout() === "dock";
  const { data: project } = useGetProject({ id: projectId, workspaceId });
  const [isCreateProjectModalOpen, setIsCreateProjectModalOpen] =
    useState(false);
  // This package only mounts inside Lia's product shell. Donor sidebar toggle
  // and workspace/project crumbs duplicate the host title row — keep the
  // symbols so the copied tree stays recognizable, but do not render them.
  const showHostShellChrome = false;

  useProjectWebSocket(projectId);

  const resolvedView =
    activeView ??
    (location.pathname.includes("/backlog")
      ? "backlog"
      : location.pathname.includes("/calendar")
        ? "calendar"
        : location.pathname.includes("/gantt")
          ? "gantt"
          : "board");

  const handleNavigateToBacklog = () => {
    navigate({
      to: "/dashboard/workspace/$workspaceId/project/$projectId/backlog",
      params: { workspaceId, projectId },
    });
  };

  const handleNavigateToBoard = () => {
    navigate({
      to: "/dashboard/workspace/$workspaceId/project/$projectId/board",
      params: { workspaceId, projectId },
    });
  };

  const handleNavigateToCalendar = () => {
    navigate({
      to: "/dashboard/workspace/$workspaceId/project/$projectId/calendar",
      params: { workspaceId, projectId },
    });
  };

  const handleNavigateToGantt = () => {
    navigate({
      to: "/dashboard/workspace/$workspaceId/project/$projectId/gantt",
      params: { workspaceId, projectId },
    });
  };

  const handleProjectSwitch = (nextProjectId: string) => {
    navigate({
      to:
        resolvedView === "backlog"
          ? "/dashboard/workspace/$workspaceId/project/$projectId/backlog"
          : resolvedView === "calendar"
            ? "/dashboard/workspace/$workspaceId/project/$projectId/calendar"
            : resolvedView === "gantt"
              ? "/dashboard/workspace/$workspaceId/project/$projectId/gantt"
              : "/dashboard/workspace/$workspaceId/project/$projectId/board",
      params: {
        workspaceId,
        projectId: nextProjectId,
      },
    });
  };

  return (
    <Layout>
      <Layout.Header className="h-12 border-border/80 px-2">
        <div
          data-tasker-project-toolbar=""
          className={cn(
            "relative flex min-w-0 w-full items-center gap-2",
            compactDock ? "justify-end" : "justify-between",
          )}
        >
          <div
            className={cn(
              "flex min-w-0 shrink-0 items-center gap-2",
              compactDock && "order-2 shrink-0",
            )}
          >
            {showHostShellChrome ? (
              <>
                <TooltipProvider>
                  <Tooltip>
                    <TooltipTrigger asChild>
                      <SidebarTrigger className="-ml-1 h-7 w-7 cursor-pointer text-foreground/85 hover:text-foreground" />
                    </TooltipTrigger>
                    <TooltipContent>
                      <p className="flex items-center gap-2 text-[10px]">
                        Toggle sidebar
                        <KbdSequence
                          keys={[
                            shortcuts.sidebar.prefix,
                            shortcuts.sidebar.toggle,
                          ]}
                        />
                      </p>
                    </TooltipContent>
                  </Tooltip>
                </TooltipProvider>

                <div className="h-4 w-px shrink-0 bg-border/80" />

                <div className="hidden min-w-0 items-center gap-1 md:flex">
                  <WorkspaceCrumbSelect />
                  <span className="text-foreground/30 text-xs">/</span>
                  <ProjectCrumbSelect
                    workspaceId={workspaceId}
                    projectId={projectId}
                    projectName={project?.name}
                    onSelectProject={handleProjectSwitch}
                    onAddProject={() => setIsCreateProjectModalOpen(true)}
                  />
                </div>

                <div className="md:hidden">
                  <MobileProjectNav
                    workspaceId={workspaceId}
                    projectId={projectId}
                    activeView={resolvedView}
                    onSelectBacklog={handleNavigateToBacklog}
                    onSelectBoard={handleNavigateToBoard}
                    onSelectCalendar={handleNavigateToCalendar}
                    onSelectGantt={handleNavigateToGantt}
                    onSelectProject={handleProjectSwitch}
                    onAddProject={() => setIsCreateProjectModalOpen(true)}
                  />
                </div>
              </>
            ) : null}

            {showViewSwitcher && (
              <ToggleGroup
                aria-label="Task pages"
                className="flex max-w-[calc(100vw-1rem)] overflow-x-auto"
                onValueChange={(value) => {
                  if (value === "backlog") handleNavigateToBacklog();
                  if (value === "board") handleNavigateToBoard();
                  if (value === "calendar") handleNavigateToCalendar();
                  if (value === "gantt") handleNavigateToGantt();
                }}
                size="sm"
                spacing={0}
                type="single"
                value={resolvedView}
                variant="outline"
              >
                <ToggleGroupItem
                  aria-label="Backlog page"
                  className="h-7 min-h-0 gap-1.5 px-2.5 text-xs font-medium active:scale-95 data-pressed:border-primary/60 data-pressed:bg-primary data-pressed:text-primary-foreground data-[state=on]:border-primary/60 data-[state=on]:bg-primary data-[state=on]:text-primary-foreground"
                  value="backlog"
                >
                  <SquircleDashed className="size-3" />
                  Backlog
                </ToggleGroupItem>
                <ToggleGroupItem
                  aria-label="Tasks page"
                  className="h-7 min-h-0 gap-1.5 px-2.5 text-xs font-medium active:scale-95 data-pressed:border-primary/60 data-pressed:bg-primary data-pressed:text-primary-foreground data-[state=on]:border-primary/60 data-[state=on]:bg-primary data-[state=on]:text-primary-foreground"
                  value="board"
                >
                  <SquareKanban className="size-3" />
                  Tasks
                </ToggleGroupItem>
                <ToggleGroupItem
                  aria-label="Calendar page"
                  className="h-7 min-h-0 gap-1.5 px-2.5 text-xs font-medium active:scale-95 data-pressed:border-primary/60 data-pressed:bg-primary data-pressed:text-primary-foreground data-[state=on]:border-primary/60 data-[state=on]:bg-primary data-[state=on]:text-primary-foreground"
                  value="calendar"
                >
                  <Calendar className="size-3" />
                  Calendar
                </ToggleGroupItem>
                <ToggleGroupItem
                  aria-label="Gantt page"
                  className="h-7 min-h-0 gap-1.5 px-2.5 text-xs font-medium active:scale-95 data-pressed:border-primary/60 data-pressed:bg-primary data-pressed:text-primary-foreground data-[state=on]:border-primary/60 data-[state=on]:bg-primary data-[state=on]:text-primary-foreground"
                  value="gantt"
                >
                  <CalendarDays className="size-3" />
                  Gantt
                </ToggleGroupItem>
              </ToggleGroup>
            )}
          </div>

          <div
            className={cn(
              "flex min-w-0 items-center gap-1.5 overflow-x-auto",
              compactDock
                ? "order-1 ml-auto max-w-full justify-end"
                : "absolute left-1/2 max-w-[calc(100%-1rem)] -translate-x-1/2 justify-center",
            )}
          >
            {headerActions}
          </div>
        </div>
      </Layout.Header>

      <Layout.Content>{children}</Layout.Content>

      <CreateProjectModal
        open={isCreateProjectModalOpen}
        onClose={() => setIsCreateProjectModalOpen(false)}
      />
    </Layout>
  );
}
