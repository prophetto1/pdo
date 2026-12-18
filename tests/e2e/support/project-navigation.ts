import type { Page } from '@playwright/test'

export async function chooseThreadTool(page: Page, label: 'Conversation' | 'Participants' | 'File inspection activity' | 'Browser' | 'Working folder' | 'Images') {
  const dock = page.locator('#dock')
  if (label === 'Participants') {
    await page.getByRole('button', { name: 'Thread tools', exact: true }).click()
    await page.getByRole('menuitem', { name: 'Participants', exact: true }).click()
    return
  }
  if (label === 'Conversation') {
    await page.getByRole('button', { name: 'Hide side panel', exact: true }).click()
    await dock.waitFor({ state: 'hidden' })
    return
  }

  const showDock = page.getByRole('button', { name: 'Show side panel', exact: true })
  await dock.or(showDock).first().waitFor({ state: 'visible' })
  if (!await dock.isVisible()) await showDock.click()
  await dock.waitFor({ state: 'visible' })

  if (label === 'Browser' || label === 'File inspection activity') {
    const tab = label === 'Browser' ? 'Browser' : 'Activity'
    await dock.getByRole('tab', { name: tab, exact: true }).click()
    return
  }
  await dock.getByRole('button', { name: 'Work Dock options', exact: true }).click()
  await page.getByRole('menuitem', { name: label, exact: true }).click()
}

export async function chooseWorkspaceItem(page: Page, label: 'Models & connections' | 'Runtimes' | 'Workspace overview' | 'AI configuration' | 'Local environment') {
  await page.getByRole('button', { name: /^Workspace menu,/ }).click()
  await page.getByRole('menuitem', { name: label, exact: true }).click()
}
