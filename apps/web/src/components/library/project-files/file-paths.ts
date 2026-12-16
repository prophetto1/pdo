/* Adapted from OpenAgents workspace/frontend/components/files/file-paths.ts
 * (commit 4d8890c382ae0951ee29090ace8d292232099a3c, Apache-2.0).
 * P1 keeps only the basename/dirname helpers; donor folder derivation is out
 * of scope. See apps/web/third-party/openagents/project-files/PROVENANCE.md. */

/** Get the basename of a path (last segment after /). */
export function basename(path: string): string {
  const parts = path.split('/')
  return parts[parts.length - 1] || path
}

/** The folder a path lives in — '' for a file sitting at the root. */
export function dirname(path: string): string {
  const idx = path.lastIndexOf('/')
  return idx === -1 ? '' : path.slice(0, idx)
}
