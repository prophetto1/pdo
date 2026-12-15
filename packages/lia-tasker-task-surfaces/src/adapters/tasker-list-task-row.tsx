import type { ComponentProps, CSSProperties } from "react";

import DonorTaskRow from "../../donor/apps/web/src/components/list-view/task-row";
import { getTaskRowHierarchy } from "./task-row-hierarchy";
import "./tasker-row-hierarchy.css";

export default function TaskerListTaskRow(
  props: ComponentProps<typeof DonorTaskRow>,
) {
  const hierarchy = getTaskRowHierarchy(props.task.subtaskDepth);
  const style = {
    display: "contents",
    "--lia-tasker-subtask-indent": `${hierarchy.indentPx}px`,
  } as CSSProperties;

  return (
    <div
      data-lia-tasker-row-kind="list"
      data-lia-tasker-subtask-row={hierarchy.isSubtask ? "" : undefined}
      style={style}
    >
      <DonorTaskRow {...props} />
    </div>
  );
}
