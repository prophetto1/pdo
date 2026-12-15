import assert from 'node:assert/strict'
import test from 'node:test'
import { readWorkspaceTreeResponse } from './workspace-tree-stream.ts'

const identity = { repository_public_id: 'repo-a', repository_attachment_public_id: 'attachment-a', root: 'Fixture' }
const frame = (sequence: number, kind: string, files: string[], fileCount: number, extra = {}) => ({
  protocol: 'pdo.workspace.tree.v1', sequence, kind, ...identity,
  files, directories: [], file_count: fileCount, directory_count: 0,
  sort_keys: Object.fromEntries(files.map(path => [path, path.toLowerCase()])), ...extra,
})
function response(frames: object[], chunkSize = 19) {
  const bytes = new TextEncoder().encode(frames.map(f => JSON.stringify(f) + '\n').join(''))
  return new Response(new ReadableStream({
    start(controller) {
      for (let i = 0; i < bytes.length; i += chunkSize) controller.enqueue(bytes.slice(i, i + chunkSize))
      controller.close()
    },
  }), { headers: { 'content-type': 'application/x-ndjson' } })
}

test('delivers bounded progress, handles split Unicode, and requires completion', async () => {
  const progress: number[] = []
  const result = await readWorkspaceTreeResponse(response([
    frame(0, 'page', ['café.txt'], 1), frame(1, 'page', ['later.txt'], 2), frame(2, 'complete', [], 2),
  ], 1), { onProgress: p => progress.push(p.tree.files.length) })
  assert.deepEqual(result.files, ['café.txt', 'later.txt'])
  assert.equal(result.truncated, false)
  assert.ok(progress.includes(1), 'First page must be observable before completion')
})

test('EOF without completion never becomes a complete empty or partial tree', async () => {
  await assert.rejects(readWorkspaceTreeResponse(response([frame(0, 'page', ['a.txt'], 1)])), /complete/i)
})

test('rejects mixed attachment or repository identity before exposing that page', async () => {
  let calls = 0
  await assert.rejects(readWorkspaceTreeResponse(response([
    frame(0, 'page', ['a.txt'], 1),
    frame(1, 'page', ['foreign.txt'], 2, { repository_attachment_public_id: 'foreign' }),
  ]), { onProgress: () => { calls += 1 } }), /attachment|identity/i)
  assert.equal(calls, 1)
})

test('rejects duplicate rows, wrong counts, oversized pages, and escaping paths', async () => {
  await assert.rejects(readWorkspaceTreeResponse(response([
    frame(0, 'page', ['a.txt'], 1), frame(1, 'page', ['a.txt'], 2),
  ])), /duplicate/i)
  await assert.rejects(readWorkspaceTreeResponse(response([frame(0, 'page', ['a.txt'], 3)])), /count/i)
  await assert.rejects(readWorkspaceTreeResponse(response([frame(0, 'page', Array.from({ length: 129 }, (_, i) => `${i}.txt`), 129)])), /page/i)
  await assert.rejects(readWorkspaceTreeResponse(response([frame(0, 'page', ['../secret'], 1)])), /path/i)
})

test('abort cancels a stalled body and retains AbortError semantics', async () => {
  let canceled = false
  const abort = new AbortController()
  const body = new ReadableStream<Uint8Array>({
    start(controller) { controller.enqueue(new TextEncoder().encode(JSON.stringify(frame(0, 'page', ['a.txt'], 1)) + '\n')) },
    cancel() { canceled = true },
  })
  await assert.rejects(readWorkspaceTreeResponse(new Response(body, { headers: { 'content-type': 'application/x-ndjson' } }), {
    signal: abort.signal, onProgress: () => abort.abort(),
  }), (error: unknown) => error instanceof Error && error.name === 'AbortError')
  assert.equal(canceled, true)
})

test('legacy JSON shape remains compatible and truncated remains explicit', async () => {
  const value = { ...identity, files: ['a.txt'], directories: [], truncated: true }
  const result = await readWorkspaceTreeResponse(new Response(JSON.stringify(value), { headers: { 'content-type': 'application/json' } }))
  assert.deepEqual(result, value)
})

test('server failure remains failure even after valid rows', async () => {
  await assert.rejects(readWorkspaceTreeResponse(response([
    frame(0, 'page', ['a.txt'], 1),
    frame(1, 'error', [], 1, { error: { code: 'workspace_authority_changed', message: 'Repository access changed.' } }),
  ])), /Repository access changed/)
})

test('final ordering preserves the server Unicode casefold order, not JavaScript lowercase order', async () => {
  const result = await readWorkspaceTreeResponse(response([
    frame(0, 'page', ['Z.txt', 'ß.txt', 'SS.txt'], 3, {
      sort_keys: { 'Z.txt': 'z.txt', 'ß.txt': 'ss.txt', 'SS.txt': 'ss.txt' },
    }), frame(1, 'complete', [], 3),
  ]))
  assert.deepEqual(result.files, ['SS.txt', 'ß.txt', 'Z.txt'])
})
