import assert from 'node:assert/strict'
import test from 'node:test'
import { projectContextDestinations, projectNavigationDestinations, projectThreadReturn, withThreadReturn } from './project-context-navigation.ts'

const a = { organizationPublicId: 'org_a', projectPublicId: 'project_a' }
const chat = '/o/org_a/p/project_a/session/room_a/chat/child_a'
const files = '/o/org_a/p/project_a/library'
const from = (href: string) => new URLSearchParams({ from: href }).toString()

test('project pages and threads expose the same eight primary destinations', () => {
  assert.deepEqual(projectContextDestinations, ['library', 'projectFiles', 'threads', 'routines', 'issues', 'knowledge', 'agents', 'skills'])
})

test('the Tasker pilot adds Tasks alongside Issues when configured', () => {
  assert.deepEqual(projectNavigationDestinations(false), projectContextDestinations)
  assert.deepEqual(projectNavigationDestinations(true), [
    'library', 'projectFiles', 'threads', 'routines', 'issues', 'tasks', 'knowledge', 'agents', 'skills',
  ])
})

test('the exact child thread survives a project page and a reload', () => {
  assert.equal(projectThreadReturn(a, chat + '/', '?setup=catalog'), chat)
  const href = withThreadReturn('/o/org_a/p/project_a/agents?customizations=skills', chat)
  const url = new URL(href, 'http://fixture')
  assert.equal(url.searchParams.get('customizations'), 'skills')
  assert.equal(projectThreadReturn(a, url.pathname, url.search), chat)
  assert.equal(projectThreadReturn(a, files, '', chat), chat)
  assert.equal(withThreadReturn(files, null), files)
})

test('a page without a selected chat does not acquire one from another scope or an arbitrary URL', () => {
  for (const value of [chat.replace('project_a','project_b'), chat.replace('org_a','org_b'), 'https://elsewhere.example' + chat, files]) {
    assert.equal(projectThreadReturn(a, files, from(value)), null)
    assert.equal(projectThreadReturn(a, files, '', value), null)
  }
  assert.equal(projectThreadReturn(a, files, from(chat) + '&' + from(chat)), null)
})
