import { createContext, type ReactNode, useContext } from "react";

import {
  type TaskerRequestScope,
  type TaskerRequestClient,
} from "./tasker-client";

const TaskerClientContext = createContext<TaskerRequestClient | null>(null);

export function TaskerClientProvider({
  children,
  client,
}: {
  children: ReactNode;
  client: TaskerRequestClient;
}) {
  return (
    <TaskerClientContext.Provider value={client}>
      {children}
    </TaskerClientContext.Provider>
  );
}

export function requireTaskerClient(
  client: TaskerRequestClient | null,
  expectedScope?: TaskerRequestScope,
): TaskerRequestClient {
  if (!client) {
    throw new Error(
      "Tasker client is unavailable outside TaskerClientProvider.",
    );
  }
  if (
    expectedScope &&
    (client.scope.organizationPublicId !== expectedScope.organizationPublicId ||
      client.scope.projectPublicId !== expectedScope.projectPublicId)
  ) {
    throw new Error(
      "Captured Tasker client does not match the mounted Tasker scope.",
    );
  }
  return client;
}

export function useTaskerClient(
  expectedScope?: TaskerRequestScope,
): TaskerRequestClient {
  return requireTaskerClient(useContext(TaskerClientContext), expectedScope);
}
