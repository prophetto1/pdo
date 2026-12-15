import { useQueryClient } from "@tanstack/react-query";
import { useCallback, useMemo, useState } from "react";

import {
  TaskerAuthProvider,
  type TaskerAuthOrganization,
  type TaskerAuthUser,
  type TaskerMembershipRole,
} from "./adapters/tasker-auth";
import {
  createTaskerClient,
  type TaskerCookieSession,
  type TaskerTransport,
} from "./adapters/tasker-client";
import { TaskerClientProvider } from "./adapters/tasker-client-context";
import { TaskerRouterProvider } from "./adapters/tasker-router";
import { ProjectNotesWorkspace } from "./ProjectNotesWorkspace";

export type ProjectNotesSurfaceProps = {
  className?: string;
  currentUser?: TaskerAuthUser | null;
  invalidateCookieSession?: () => void;
  membershipRole?: TaskerMembershipRole | null;
  organizationName?: string | null;
  organizationPublicId: string | null;
  projectName: string;
  projectPublicId: string;
  serviceBaseUrl?: string | null;
  transport?: TaskerTransport;
  withCookieSession?: TaskerCookieSession;
};

type NotesServiceFailure = "authorization" | "unreachable" | null;

/** Dedicated Notes presentation boundary; Tasker task routes never mount it. */
export function ProjectNotesSurface({
  className,
  currentUser,
  invalidateCookieSession,
  membershipRole,
  organizationName,
  organizationPublicId,
  projectName,
  projectPublicId,
  serviceBaseUrl,
  transport,
  withCookieSession,
}: ProjectNotesSurfaceProps) {
  // Bind the workspace to LiaQueryProvider so Home, dock, and full Notes share
  // one projectNotesQueryKey cache. Never construct a nested QueryClient.
  useQueryClient();
  const [serviceFailure, setServiceFailure] =
    useState<NotesServiceFailure>(null);

  const scopedTransport = useCallback<TaskerTransport>(
    async (input, init) => {
      try {
        const response = await (transport ?? fetch)(input, init);
        if (response.status === 401 || response.status === 403) {
          setServiceFailure("authorization");
        } else if (response.status >= 500) {
          setServiceFailure("unreachable");
        } else {
          setServiceFailure(null);
        }
        return response;
      } catch (error) {
        setServiceFailure("unreachable");
        throw error;
      }
    },
    [transport],
  );

  const taskerClient = useMemo(
    () =>
      createTaskerClient({
        baseUrl: serviceBaseUrl,
        scope: {
          organizationPublicId,
          projectPublicId,
        },
        transport: scopedTransport,
        invalidateCookieSession,
        withCookieSession,
      }),
    [
      invalidateCookieSession,
      organizationPublicId,
      projectPublicId,
      scopedTransport,
      serviceBaseUrl,
      withCookieSession,
    ],
  );

  const organization = useMemo<TaskerAuthOrganization | null>(() => {
    if (!organizationPublicId) return null;
    return {
      id: organizationPublicId,
      name: organizationName?.trim() || organizationPublicId,
      slug: organizationPublicId,
    };
  }, [organizationName, organizationPublicId]);

  const routerValue = useMemo(
    () => ({
      params: {
        workspaceId: organizationPublicId ?? "",
        projectId: projectPublicId,
      },
      pathname: `/dashboard/workspace/${organizationPublicId ?? ""}/project/${projectPublicId}/notes`,
      search: {},
      navigate: () => undefined,
    }),
    [organizationPublicId, projectPublicId],
  );

  if (serviceFailure) {
    return (
      <div
        className={className ?? "h-full min-h-0 w-full"}
        data-project-notes-unavailable={serviceFailure}
      >
        <div className="flex h-full min-h-0 w-full flex-col items-center justify-center gap-3 px-6 text-center text-sm text-muted-foreground">
          <p>
            {serviceFailure === "authorization"
              ? "Notes are unavailable because the note service did not accept the current Lia session."
              : "Notes are unavailable because the note service could not be reached."}
          </p>
          <button
            className="rounded-md border border-border bg-background px-3 py-1.5 text-xs font-medium text-foreground hover:bg-accent"
            onClick={() => setServiceFailure(null)}
            type="button"
          >
            Try again
          </button>
        </div>
      </div>
    );
  }

  return (
    <div
      className={className ?? "h-full min-h-0 w-full overflow-hidden"}
      data-project-notes-query-client="host"
      data-project-notes-surface=""
      data-project-public-id={projectPublicId}
    >
      <TaskerClientProvider client={taskerClient}>
        <TaskerAuthProvider
          membershipRole={membershipRole}
          organization={organization}
          user={currentUser}
        >
          <TaskerRouterProvider value={routerValue}>
            <ProjectNotesWorkspace projectName={projectName} />
          </TaskerRouterProvider>
        </TaskerAuthProvider>
      </TaskerClientProvider>
    </div>
  );
}
