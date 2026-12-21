import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { test } from 'node:test'

const webRoot = new URL('../', import.meta.url)

async function source(relativePath) {
  return readFile(new URL(relativePath, webRoot), 'utf8')
}

test('project client exposes one typed plan and command contract', async () => {
  const client = await source('src/lib/projects-client.ts')
  for (const operation of [
    'create',
    'open',
    'reconnect',
    'initialize',
    'repair',
    'adopt',
    'blocked',
  ]) {
    assert.match(client, new RegExp(`\\| '${operation}'`))
  }
  assert.match(client, /organizationProjectsApiPath\(organizationPublicId, '\/folder-plan'\)/)
  assert.match(client, /expected_operation: ProjectFolderExecutableOperation/)
  assert.match(client, /plan_token: string/)
})

test('structured API errors retain the lifecycle code used for recovery decisions', async () => {
  const api = await source('src/lib/pdo-api.ts')

  assert.match(api, /readonly code\?: string/)
  assert.match(api, /constructor\(message: string, status: number, code\?: string\)/)
  assert.match(api, /this\.code = code/)
  assert.match(api, /const code = structuredErrorCode\(detail\)/)
  assert.match(api, /new PdoApiError\(message, response\.status, code\)/)
})

test('new project and existing project use the same planner and executor', async () => {
  const [flow, projects, openProjectHook] = await Promise.all([
    source('src/components/projects/ProjectCreationDialogFlow.tsx'),
    source('src/routes/projects.tsx'),
    source('src/hooks/use-open-project.ts'),
  ])

  assert.match(flow, /planProjectFolder\(organizationPublicId/)
  assert.match(flow, /executeProjectFolderPlan\(organizationPublicId/)
  assert.match(flow, /expected_project_id: existingProject\.project_id/)
  assert.match(flow, /expected_operation: plan\.operation/)
  assert.match(flow, /plan_token: plan\.plan_token/)
  assert.match(flow, /local_path: plan\.selected_path/)
  assert.match(flow, /setReviewPath\(plan\.selected_path\)/)
  assert.match(flow, /await planMutation\.mutateAsync/)
  assert.match(flow, /error instanceof PdoApiError/)
  assert.match(
    flow,
    /setReviewPlan\(null\)\s+setReviewFormError\(message\)\s+if \(!shouldRefreshProjectFolderPlan\(error\)\) return/,
  )
  assert.match(flow, /if \(!shouldRefreshProjectFolderPlan\(error\)\) return/)
  assert.match(flow, /formErrorOnSuccess: message/)
  assert.doesNotMatch(flow, /Folder state was refreshed; review the updated operation/)
  assert.doesNotMatch(flow, /includes\(['"]already/)
  assert.doesNotMatch(flow, /registerLocalRepository|attachLocalRepositoryToProject/)

  const recoverableBlock = flow.match(
    /const RECOVERABLE_PROJECT_FOLDER_ERROR_CODES = new Set\(\[([\s\S]*?)\]\)/,
  )
  assert.ok(recoverableBlock, 'expected an explicit recoverable lifecycle-code set')
  const recoverableCodes = [...recoverableBlock[1].matchAll(/'([^']+)'/g)]
    .map((match) => match[1])
    .sort()
  assert.deepEqual(recoverableCodes, [
    'project_folder_plan_changed',
    'project_index_commit_failed',
    'project_repository_conflict',
    'repository_attachment_commit_failed',
  ].sort())
  for (const nonRecoverableCode of [
    'project_lifecycle_database_failed',
    'project_registry_commit_failed',
    'project_registry_read_failed',
    'project_registry_state_unavailable',
  ]) {
    assert.doesNotMatch(recoverableBlock[1], new RegExp(nonRecoverableCode))
  }

  assert.match(projects, /<ProjectCreationDialogFlow\s+existingProject=\{projectToAttach\}/)
  assert.match(openProjectHook, /status !== 'invalid'/)
  assert.match(openProjectHook, /'Review folder'/)
  assert.doesNotMatch(projects, /registerLocalRepository|attachLocalRepositoryToProject/)
})

test('review surface uses existing shadcn primitives and operation-specific copy', async () => {
  const dialog = await source('src/components/projects/NewProjectReviewDialog.tsx')
  for (const primitive of ['alert', 'badge', 'button', 'dialog', 'field', 'input', 'spinner']) {
    assert.match(dialog, new RegExp(`@/components/ui/${primitive}`))
  }
  for (const label of [
    'Create project',
    'Open project',
    'Reconnect and open',
    'Initialize and open',
    'Repair and open',
    'Adopt and open',
    'Folder cannot be used',
  ]) {
    assert.match(dialog, new RegExp(label))
  }
  assert.match(dialog, /plan\?\.operation === 'blocked'/)
  assert.match(dialog, /plan\?\.allowed && operationCopy/)
  assert.match(dialog, /plan\.allowed && plan\.restore_access/)
  assert.match(dialog, /readOnly=\{!editableName\}/)
  assert.match(dialog, /aria-busy/)
  assert.match(dialog, /active:scale-95/)
})
