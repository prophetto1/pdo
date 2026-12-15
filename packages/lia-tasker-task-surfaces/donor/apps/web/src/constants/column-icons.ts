// @ts-nocheck
import {
  Archive,
  Circle,
  CircleArrowRight,
  CircleCheck,
  CircleChevronRight,
  CircleDashed,
} from "@tasker/icons";
import projectIcons from "./project-icons";

export const DEFAULT_COLUMN_ICON_NAMES = {
  "to-do": "Circle",
  "in-progress": "CircleChevronRight",
  "in-review": "CircleArrowRight",
  done: "CircleCheck",
  archived: "Archive",
  planned: "CircleDashed",
} as const;

const columnIcons = {
  ...projectIcons,
  Circle,
  CircleArrowRight,
  CircleCheck,
  CircleChevronRight,
  CircleDashed,
  Archive,
};

export type ColumnIconName = keyof typeof columnIcons;

export default columnIcons;
