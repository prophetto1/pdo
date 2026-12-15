import React, {
  createContext,
  type PropsWithChildren,
  useContext,
} from "react";
import type { TaskerAuthMember, TaskerAuthUser, TaskerMembershipRole } from "../project-tasks-contract";
export type { TaskerAuthMember, TaskerAuthUser, TaskerMembershipRole } from "../project-tasks-contract";

export type TaskerAuthOrganization = {
  id: string;
  name: string;
  slug: string;
  logo?: string | null;
  metadata?: unknown;
};

type TaskerAuthValue = {
  user: TaskerAuthUser | null;
  organization: TaskerAuthOrganization | null;
  isLoading: boolean;
  membershipRole: TaskerMembershipRole | null;
  members: TaskerAuthMember[];
};

export const AuthContext = createContext<TaskerAuthValue>({
  user: null,
  organization: null,
  isLoading: false,
  membershipRole: null,
  members: [],
});

export function TaskerAuthProvider({
  children,
  membershipRole = null,
  members,
  organization,
  user,
}: PropsWithChildren<{
  membershipRole?: TaskerMembershipRole | null;
  members?: TaskerAuthMember[];
  organization?: TaskerAuthOrganization | null;
  user?: TaskerAuthUser | null;
}>) {
  return (
    <AuthContext.Provider
      value={{
        user: user ?? null,
        organization: organization ?? null,
        isLoading: false,
        membershipRole: membershipRole ?? null,
        members: members ?? [],
      }}
    >
      {children}
    </AuthContext.Provider>
  );
}

export function useAuth() {
  return useContext(AuthContext);
}

const emptyResult = async <T,>(data: T) => ({ data, error: null });

export const authClient = {
  useSession: () => {
    const { user, isLoading } = useAuth();
    return { data: user ? { user } : null, isPending: isLoading };
  },
  useActiveOrganization: () => {
    const { organization, isLoading } = useAuth();
    return { data: organization, error: null, isPending: isLoading };
  },
  useListOrganizations: () => {
    const { organization, isLoading } = useAuth();
    return {
      data: organization ? [organization] : [],
      error: null,
      isPending: isLoading,
    };
  },
  signOut: () => emptyResult(null),
  organization: {
    create: () => emptyResult(null),
    getActiveMember: (_options?: unknown) =>
      emptyResult<TaskerAuthMember | null>(null),
    getFullOrganization: (_options?: unknown) =>
      emptyResult<TaskerAuthOrganization | null>(null),
    hasPermission: (_options?: unknown) =>
      emptyResult({ success: false }),
    list: () => emptyResult<TaskerAuthOrganization[]>([]),
    listInvitations: () => emptyResult([]),
    listMembers: (_options?: unknown) =>
      emptyResult<{ members: TaskerAuthMember[]; total: number }>({
        members: [],
        total: 0,
      }),
    listUserInvitations: () => emptyResult([]),
    setActive: () => emptyResult(null),
  },
};

export default function AuthProvider({
  children,
}: PropsWithChildren) {
  return children;
}
