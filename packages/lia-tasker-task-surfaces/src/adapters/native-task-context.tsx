import { createContext, type ReactNode, useContext } from "react";
import type { NativeTaskSurface } from "./native-task-surface";
import type { TaskerProjectStoreScope } from "./tasker-project-store";

const NativeTaskContext = createContext<NativeTaskSurface | null>(null);

/** Injection only: the application owns authentication and the capability lifetime. */
export function NativeTaskSurfaceProvider({
  children,
  scope,
  value,
}: {
  children: ReactNode;
  scope: TaskerProjectStoreScope;
  value?: NativeTaskSurface;
}) {
  if (
    value &&
    (value.scope.accountUserId !== scope.accountUserId ||
      value.scope.organizationPublicId !== scope.organizationPublicId ||
      value.scope.projectPublicId !== scope.projectPublicId)
  ) {
    throw new Error(
      "Native task capability does not match the mounted Lia scope.",
    );
  }
  return (
    <NativeTaskContext.Provider value={value ?? null}>
      {children}
    </NativeTaskContext.Provider>
  );
}

export function useNativeTaskSurface(expectedScope?: {
  organizationPublicId: string;
  projectPublicId: string;
}) {
  const value = useContext(NativeTaskContext);
  if (
    value &&
    expectedScope &&
    (value.scope.organizationPublicId !== expectedScope.organizationPublicId ||
      value.scope.projectPublicId !== expectedScope.projectPublicId)
  ) {
    throw new Error("Native task read does not match the mounted Lia scope.");
  }
  return value;
}
