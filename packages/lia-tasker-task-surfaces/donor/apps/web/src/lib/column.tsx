// @ts-nocheck
import { Circle, CircleCheck } from "@tasker/icons";
import columnIcons, {
  DEFAULT_COLUMN_ICON_NAMES,
} from "@/constants/column-icons";

export const getColumnIcon = (
  columnId: string,
  isFinal?: boolean,
  iconName?: string | null,
) => {
  const resolvedIconName =
    iconName ||
    DEFAULT_COLUMN_ICON_NAMES[
      columnId as keyof typeof DEFAULT_COLUMN_ICON_NAMES
    ];
  const Icon =
    resolvedIconName &&
    columnIcons[resolvedIconName as keyof typeof columnIcons];

  if (Icon) {
    return (
      <Icon
        className="w-4 h-4 text-muted-foreground"
        strokeWidth={1.5}
      />
    );
  }

  return isFinal ? (
    <CircleCheck
      className="w-4 h-4 text-muted-foreground"
      strokeWidth={1.5}
    />
  ) : (
    <Circle
      className="w-4 h-4 text-muted-foreground"
      strokeWidth={1.5}
    />
  );
};
