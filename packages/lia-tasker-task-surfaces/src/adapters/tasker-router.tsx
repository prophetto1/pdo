import {
  createContext,
  type ComponentType,
  type PropsWithChildren,
  useContext,
} from "react";

export type TaskerRouteParams = {
  workspaceId: string;
  projectId: string;
  taskId?: string;
};

export type TaskerSearch = {
  taskId?: string;
};

export type TaskerSurfaceLayout = "default" | "dock";

export type TaskerNavigateOptions = {
  to?: string;
  params?: Partial<TaskerRouteParams>;
  search?: TaskerSearch | ((previous: TaskerSearch) => TaskerSearch);
  replace?: boolean;
};

type TaskerRouterValue = {
  params: TaskerRouteParams;
  pathname: string;
  search: TaskerSearch;
  surfaceLayout?: TaskerSurfaceLayout;
  navigate: (options: TaskerNavigateOptions | string) => void;
};

const TaskerRouterContext = createContext<TaskerRouterValue | null>(null);

export function TaskerRouterProvider({
  children,
  value,
}: PropsWithChildren<{ value: TaskerRouterValue }>) {
  return (
    <TaskerRouterContext.Provider value={value}>
      {children}
    </TaskerRouterContext.Provider>
  );
}

function useTaskerRouter() {
  const value = useContext(TaskerRouterContext);
  if (!value) {
    throw new Error("Tasker donor route rendered outside TaskerRouterProvider");
  }
  return value;
}

export function useNavigate() {
  return useTaskerRouter().navigate;
}

export function useLocation() {
  const { pathname } = useTaskerRouter();
  return { pathname };
}

export function useTaskerSurfaceLayout() {
  return useTaskerRouter().surfaceLayout ?? "default";
}

export function useParams() {
  return useTaskerRouter().params;
}

export function createFileRoute(_path: string) {
  return <TOptions extends { component: ComponentType }>(options: TOptions) => ({
    options,
    useParams: () => useTaskerRouter().params,
    useSearch: () => useTaskerRouter().search,
  });
}
