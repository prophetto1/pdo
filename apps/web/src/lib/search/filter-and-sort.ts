/** Fuzzy match scoring adapted from dbase search-modal (Apache 2.0). */

function scoreMatch(value: string, search: string): number {
  if (!search) return 1
  const valueLower = value.toLowerCase()
  const searchLower = search.toLowerCase()

  if (valueLower === searchLower) return 1
  if (valueLower.startsWith(searchLower)) return 0.9
  if (valueLower.includes(searchLower)) return 0.7

  const words = searchLower.split(/\s+/).filter(Boolean)
  if (words.length > 1 && words.every((word) => valueLower.includes(word))) {
    return 0.5
  }

  return 0
}

export function filterAndSort<T>(items: T[], toValue: (item: T) => string, search: string): T[] {
  if (!search.trim()) return items
  const scored: [T, number][] = []
  for (const item of items) {
    const score = scoreMatch(toValue(item), search)
    if (score > 0) scored.push([item, score])
  }
  scored.sort((a, b) => b[1] - a[1])
  return scored.map(([item]) => item)
}
