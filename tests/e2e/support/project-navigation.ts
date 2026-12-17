import type { Page } from '@playwright/test'

export async function chooseThreadTool(page: Page, label: 'Conversation' | 'Participants' | 'File inspection activity' | 'Browser' | 'Working folder' | 'Images') {
  await page.getByRole('button', { name: 'Thread tools', exact: true }).click()
  await page.getByRole('menuitem', { name: label, exact: true }).click()
}

export async function chooseWorkspaceItem(page: Page, label: 'Models & connections' | 'Runtimes' | 'Workspace overview' | 'AI configuration' | 'Local environment') {
  await page.getByRole('button', { name: /^Workspace menu,/ }).click()
  await page.getByRole('menuitem', { name: label, exact: true }).click()
}
