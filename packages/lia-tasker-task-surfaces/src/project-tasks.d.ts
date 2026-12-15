import type { ReactElement } from "react";
import type { TaskerProjectTasksSurfaceProps } from "./project-tasks-contract";

export type { TaskerProjectTasksSurfaceProps, TaskerSurfaceView } from "./project-tasks-contract";
export function TaskerProjectTasksSurface(props: TaskerProjectTasksSurfaceProps): ReactElement;
export function preloadTaskerBoardRoute(): Promise<void>;
