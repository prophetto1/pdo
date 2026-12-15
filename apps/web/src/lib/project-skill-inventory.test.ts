import assert from 'node:assert/strict'
import test from 'node:test'

import { filterProjectSkills, projectSkills } from './project-skill-inventory.ts'
import type { ProjectCustomizationItem } from './project-customizations-api'

function file(name: string): ProjectCustomizationItem {
  const path = `skills/${name}/SKILL.md`
  return { id: `project-skill:${path}`, name, description: `Project skill at ${path}`,
    group: 'Project', origin: 'pdo-project', relative_path: path, agent_public_ids: [] }
}

const declared: ProjectCustomizationItem = {
  id: 'declared-skill:a', name: 'review', description: 'Declared by 1 project agent',
  group: 'Agent declarations', origin: 'agent-declaration', relative_path: null, agent_public_ids: ['a'],
}
const inventory = projectSkills([file('review'), file('documents/review'), file('declarations/review'), declared])

test('category and search intersect without coalescing same-name files and declarations', () => {
  assert.equal(filterProjectSkills(inventory, 'all', ' REVIEW ').length, 4)
  assert.deepEqual(filterProjectSkills(inventory, 'project', 'review').map((s) => s.item.id),
    ['project-skill:skills/review/SKILL.md'])
  assert.deepEqual(filterProjectSkills(inventory, 'declarations', 'review').map((s) => s.item), [declared])
  assert.deepEqual(filterProjectSkills(inventory, 'folder/declarations', 'review').map((s) => s.item.name),
    ['declarations/review'])
  assert.deepEqual(filterProjectSkills(inventory, 'folder/documents', 'unrelated'), [])
})

test('project paths provide the category and name, and preserve the exact source for detail', () => {
  const skill = filterProjectSkills(inventory, 'all', 'DOCUMENTS/review/SKILL.md')[0]!
  assert.equal(skill.title, 'review')
  assert.deepEqual(skill.category, { id: 'folder/documents', label: 'documents' })
  assert.equal(skill.item.relative_path, 'skills/documents/review/SKILL.md')
  assert.deepEqual(projectSkills([]), [])
})
