// @ts-nocheck
import {
  Circle,
  CircleArrowRight,
  CircleCheck,
  CircleChevronRight,
} from "@tasker/icons";

export const DEFAULT_COLUMNS = [
  { id: "to-do", name: "To Do", icon: Circle },
  { id: "in-progress", name: "In Progress", icon: CircleChevronRight },
  { id: "in-review", name: "In Review", icon: CircleArrowRight },
  { id: "done", name: "Done", icon: CircleCheck },
] as const;
