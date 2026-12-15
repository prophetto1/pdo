import type { ComponentProps, CSSProperties } from "react";

import DonorBacklogTaskRow from "../../donor/apps/web/src/components/backlog-list-view/backlog-task-row";
import { getTaskRowHierarchy } from "./task-row-hierarchy";
import "./tasker-row-hierarchy.css";

export default function TaskerBacklogTaskRow(
  props: ComponentProps<typeof DonorBacklogTaskRow>,
) {
  const hierarchy = getTaskRowHierarchy(props.task.subtaskDepth);
  const style = {
    display: "contents",
    "--lia-tasker-subtask-indent": `${hierarchy.indentPx}px`,
  } as CSSProperties;

  return (
    <div
      data-lia-tasker-row-kind="backlog"
      data-lia-tasker-subtask-row={hierarchy.isSubtask ? "" : undefined}
      style={style}
    >
      <DonorBacklogTaskRow {...props} />
    </div>
  );
}
