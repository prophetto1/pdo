/**
 * Kanban board depth-stack contract.
 *
 * Product board must keep three distinct surfaces (canvas / column well /
 * elevated card) so Lia theme token collapse cannot flatten the board into
 * one monotone field. Callers pass the live source text of the shipped files.
 */

export type BoardDepthSources = {
  appCss: string
  boardCss: string
  boardIndexTsx: string
  columnTsx: string
  taskCardTsx: string
}

export type BoardDepthFinding = {
  ok: boolean
  id: string
  detail: string
}

/** Markers that must never appear in host board paint selectors. */
export const BOARD_DEPTH_NON_BOARD_MARKERS = [
  'data-tasker-list',
  'data-tasker-gantt',
  'data-tasker-notes',
  'data-lia-tasker-notes-view',
  '[data-tasker-view="list"]',
  '[data-tasker-view="gantt"]',
  '[data-tasker-view="notes"]',
] as const

/**
 * Evaluate board depth contract against shipped source strings.
 * Does not invent paths or re-paint CSS — only inspects provided text.
 */
export function evaluateKanbanBoardDepthContract(
  sources: BoardDepthSources,
): BoardDepthFinding[] {
  const findings: BoardDepthFinding[] = []

  findings.push(
    check(
      'host-import',
      sources.appCss.includes('lia-tasker-board.css'),
      'apps/web stylesheet entry must import lia-tasker-board.css',
    ),
  )

  const boardCss = sources.boardCss
  findings.push(
    check(
      'host-canvas-role',
      boardCss.includes('--tasker-board-canvas') &&
        boardCss.includes('[data-tasker-board]'),
      'host board paint must define canvas role scoped to data-tasker-board',
    ),
  )
  findings.push(
    check(
      'host-well-role',
      boardCss.includes('--tasker-board-well') &&
        boardCss.includes('[data-tasker-board-column]'),
      'host board paint must define well role scoped to data-tasker-board-column',
    ),
  )
  findings.push(
    check(
      'host-card-role',
      boardCss.includes('--tasker-board-card') &&
        boardCss.includes('[data-tasker-task-card]'),
      'host board paint must define card role scoped to data-tasker-task-card',
    ),
  )

  for (const marker of BOARD_DEPTH_NON_BOARD_MARKERS) {
    findings.push(
      check(
        `host-no-${marker}`,
        !boardCss.includes(marker),
        `host board paint must not target non-board marker ${marker}`,
      ),
    )
  }

  findings.push(
    check(
      'canvas-marker',
      sources.boardIndexTsx.includes('data-tasker-board'),
      'kanban board root must expose data-tasker-board marker',
    ),
  )
  findings.push(
    check(
      'canvas-gradient',
      /from-muted/.test(sources.boardIndexTsx) &&
        /to-background/.test(sources.boardIndexTsx),
      'kanban board canvas must use muted→background gradient classes',
    ),
  )

  findings.push(
    check(
      'column-marker',
      sources.columnTsx.includes('data-tasker-board-column'),
      'column root must expose data-tasker-board-column marker',
    ),
  )
  findings.push(
    check(
      'column-well-surface',
      /\bbg-muted\b/.test(sources.columnTsx),
      'column well must use recessed bg-muted surface',
    ),
  )
  findings.push(
    check(
      'column-not-bg-card-idle',
      !/border-border\/70 bg-card/.test(sources.columnTsx),
      'idle column well must not paint as bg-card (would collapse with cards)',
    ),
  )

  findings.push(
    check(
      'card-marker',
      sources.taskCardTsx.includes('data-tasker-task-card'),
      'task card must expose data-tasker-task-card marker',
    ),
  )
  findings.push(
    check(
      'card-elevated-surface',
      /\bbg-card\b/.test(sources.taskCardTsx),
      'task card must use elevated bg-card surface',
    ),
  )
  findings.push(
    check(
      'card-not-background-only',
      !/rounded-lg border bg-background\b/.test(sources.taskCardTsx),
      'task card must not default to bg-background (collapses into canvas/well under Lia tokens)',
    ),
  )

  findings.push(
    check(
      'surfaces-distinct',
      /\bbg-muted\b/.test(sources.columnTsx) &&
        /\bbg-card\b/.test(sources.taskCardTsx),
      'column wells (bg-muted) and task cards (bg-card) must be distinct surfaces',
    ),
  )

  return findings
}

export function kanbanBoardDepthContractPasses(
  sources: BoardDepthSources,
): boolean {
  return evaluateKanbanBoardDepthContract(sources).every((f) => f.ok)
}

export function formatBoardDepthFailures(
  findings: BoardDepthFinding[],
): string {
  return findings
    .filter((f) => !f.ok)
    .map((f) => `${f.id}: ${f.detail}`)
    .join('\n')
}

function check(id: string, ok: boolean, detail: string): BoardDepthFinding {
  return { id, ok, detail }
}
