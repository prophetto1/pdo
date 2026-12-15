import type { TypographyRoleName } from '@/lib/design-system'

/** Short labels for where a typography role appears in the product. */
export const TYPOGRAPHY_ROLE_USAGE: Partial<Record<TypographyRoleName, string>> = {
  'display.hero': 'Marketing hero, landing headlines',
  'display.title': 'Page titles, settings headers',
  'display.subtitle': 'Panel subtitles, section intros',
  'workbench.sessionTitle': 'Chat session title in workbench header',
  'workbench.boardTab': 'Board dock tab labels',
  'workbench.boardSection': 'Board section headings',
  'workbench.brandWordmark': 'Side rail brand wordmark',
  'workbench.railNav': 'Side rail primary nav labels',
  'workbench.railNavSub': 'Side rail sub-nav rows (recent sessions)',
  'workbench.railGroupLabel': 'Side rail section eyebrows',
  'workbench.railAccountName': 'Side rail account primary name',
  'workbench.railAccountMeta': 'Side rail account secondary line',
  'workbench.railMenuItem': 'Side rail account flyout menu items',
  'ui.lg': 'Prominent UI labels, large controls',
  'ui.md': 'Composer input, default control text',
  'ui.body': 'Dense workbench body, chat chrome',
  'ui.body-strong': 'Emphasized dense body text',
  'ui.body-sm': 'Secondary rows, compact lists',
  'ui.label': 'Form labels, nav items, badges',
  'ui.caption': 'Captions, helper text under fields',
  'ui.overline': 'Section overlines (e.g. Recent)',
  'ui.micro': 'Micro metadata, timestamps',
  'prose.body': 'Chat messages, markdown body',
  'prose.h1': 'Markdown H1 inside messages',
  'prose.h2': 'Markdown H2 inside messages',
  'prose.h3': 'Markdown H3 inside messages',
  'prose.h4': 'Markdown H4 inside messages',
  'code.block': 'Fenced code blocks',
  'code.inline': 'Inline code spans',
  'code.diff': 'Diff hunks, patch views',
  'code.stat': 'Diff stats (+/- counts)',
  numeric: 'Tabular numbers in UI',
  'workbench.fileListHeader': 'File tree column headers',
  'workbench.fileRow': 'File tree row labels',
  'workbench.fileRowMeta': 'File tree row metadata',
  'workbench.fileTreeStat': 'File tree size/count stats',
  'workbench.diffCode': 'Diff viewer code lines',
}

export function typographyRoleUsage(roleName: TypographyRoleName): string {
  return TYPOGRAPHY_ROLE_USAGE[roleName] ?? 'Workbench UI'
}
