// @ts-nocheck
import { useMemo } from "react";
import { useAuth } from "../../adapters/tasker-auth";

export type PermissionLevel = "owner" | "admin" | "member";

const CAPABILITIES = {
  manageProjects: { project: ["create", "update", "delete"] },
  createProjects: { project: ["create"] },
  deleteProjects: { project: ["delete"] },
  manageTasks: { task: ["create", "update", "delete"] },
  createTasks: { task: ["create"] },
  assignTasks: { task: ["assign"] },
  manageLabels: { label: ["create", "update", "delete"] },
  manageWorkspace: { workspace: ["update", "manage_settings"] },
  deleteWorkspace: { workspace: ["delete"] },
  inviteUsers: { invitation: ["create"] },
  manageTeam: { member: ["update", "delete"] },
  removeMembers: { member: ["delete"] },
} as const satisfies Record<string, Record<string, string[]>>;

type Capability = keyof typeof CAPABILITIES;
type CapabilityMap = Record<Capability, boolean>;

const taskerWriteResources = new Set(["task", "label"]);

function hasMountedPermission(
  membershipRole: "owner" | "editor" | "viewer" | null,
  permissions: Record<string, string[]>,
) {
  const resources = Object.keys(permissions);
  return (
    (membershipRole === "owner" || membershipRole === "editor") &&
    resources.length > 0 &&
    resources.every((resource) => taskerWriteResources.has(resource))
  );
}

function capabilityMap(
  membershipRole: "owner" | "editor" | "viewer" | null,
): CapabilityMap {
  const out = {} as CapabilityMap;
  for (const [key, permissions] of Object.entries(CAPABILITIES) as Array<
    [Capability, Record<string, string[]>]
  >) {
    out[key] = hasMountedPermission(membershipRole, permissions);
  }
  return out;
}

export function useWorkspacePermission() {
  const {
    isLoading,
    membershipRole,
    members,
    organization,
    user,
  } = useAuth();
  const member =
    members.find((candidate) => candidate.userId === user?.id) ?? null;
  const can = useMemo(
    () => capabilityMap(membershipRole),
    [membershipRole],
  );

  const helpers = useMemo(
    () => ({
      canManageProjects: () => can.manageProjects,
      canCreateProjects: () => can.createProjects,
      canDeleteProjects: () => can.deleteProjects,
      canManageTasks: () => can.manageTasks,
      canCreateTasks: () => can.createTasks,
      canAssignTasks: () => can.assignTasks,
      canManageLabels: () => can.manageLabels,
      canCreateLabels: () => can.manageLabels,
      canUpdateLabels: () => can.manageLabels,
      canManageWorkspace: () => can.manageWorkspace,
      canDeleteWorkspace: () => can.deleteWorkspace,
      canInviteUsers: () => can.inviteUsers,
      canManageTeam: () => can.manageTeam,
      canRemoveMembers: () => can.removeMembers,
      hasPermission: async (permissions: Record<string, string[]>) =>
        hasMountedPermission(membershipRole, permissions),
    }),
    [can, membershipRole],
  );

  return {
    ...helpers,
    workspace: organization,
    member,
    role: membershipRole ?? undefined,
    isOwner: membershipRole === "owner",
    isAdmin: membershipRole === "owner" || membershipRole === "editor",
    isCheckingPermissions: isLoading,
    isRefetchingPermissions: false,
  };
}
