const FNV_64_OFFSET = 0xcbf29ce484222325n
const FNV_64_PRIME = 0x100000001b3n
const FNV_64_MASK = 0xffffffffffffffffn

function stableNameSuffix(value: string) {
  let hash = FNV_64_OFFSET
  const normalized = value.trim().normalize('NFKC').toLocaleLowerCase('en-US')
  for (let index = 0; index < normalized.length; index += 1) {
    hash ^= BigInt(normalized.charCodeAt(index))
    hash = (hash * FNV_64_PRIME) & FNV_64_MASK
  }
  return hash.toString(36).padStart(13, '0')
}

/**
 * Build the hidden project-agent key from its visible name.
 *
 * The stable suffix prevents distinct labels that collapse to the same ASCII
 * slug—including Unicode-only labels—from silently targeting the same key.
 */
export function generatedProjectAgentName(label: string) {
  let base = label
    .trim()
    .normalize('NFKC')
    .toLocaleLowerCase('en-US')
    .replace(/[^a-z0-9_-]+/g, '-')
    .replace(/^-+|-+$/g, '')

  if (!base) base = 'agent'
  if (!/^[a-z]/.test(base)) base = `agent-${base}`

  const suffix = stableNameSuffix(label)
  const maxBaseLength = 63 - suffix.length - 1
  base = base.slice(0, maxBaseLength).replace(/[-_]+$/g, '') || 'agent'
  return `${base}-${suffix}`
}
