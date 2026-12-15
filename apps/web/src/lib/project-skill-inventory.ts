import type { ProjectCustomizationItem } from './project-customizations-api'

export type ProjectSkill = {
  item: ProjectCustomizationItem
  title: string
  category: { id: string; label: string }
}

// PDO supplies repository paths and separate manifest declarations. Keep those
// identities distinct even when an agent declares the exact same skill name.
export function projectSkills(items: readonly ProjectCustomizationItem[]): ProjectSkill[] {
  return items.map((item) => {
    if (item.origin === 'agent-declaration') {
      return { item, title: item.name, category: { id: 'declarations', label: 'Agent declarations' } }
    }
    const directories = item.relative_path?.split('/').slice(1, -1) ?? []
    const folder = directories.length > 1 ? directories[0] : undefined
    return {
      item,
      title: directories.at(-1) ?? item.name,
      category: folder
        ? { id: `folder/${folder}`, label: folder }
        : { id: 'project', label: 'Project skills' },
    }
  })
}

export function filterProjectSkills(skills: readonly ProjectSkill[], category: string, search: string) {
  const needle = search.trim().toLocaleLowerCase()
  return skills.filter(({ item, category: group }) => {
    if (category !== 'all' && group.id !== category) return false
    const searchable = [item.name, item.description, item.relative_path, group.label]
    return searchable.some((value) => value?.toLocaleLowerCase().includes(needle))
  })
}
