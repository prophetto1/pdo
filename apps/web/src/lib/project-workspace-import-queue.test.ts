import assert from 'node:assert/strict'
import test from 'node:test'

import {
  ProjectWorkspaceImportQueue,
  ProjectWorkspaceImportQueueError,
} from './project-workspace-import-queue.ts'

function file(name: string, body: string, relativePath = '') {
  const value = new File([body], name, { lastModified: 7 }) as File & {
    webkitRelativePath?: string
  }
  Object.defineProperty(value, 'webkitRelativePath', { value: relativePath })
  return value
}

test('queue preserves order, stops on first error, and retries without replay', async () => {
  const queue = new ProjectWorkspaceImportQueue(100)
  queue.load([file('one.txt', '1'), file('two.txt', '2'), file('three.txt', '3')])
  const calls: string[] = []
  let failTwo = true
  const runner = async (value: File) => {
    calls.push(value.name)
    if (value.name === 'two.txt' && failTwo) throw new Error('collision')
  }

  await queue.run(runner)
  assert.deepEqual(calls, ['one.txt', 'two.txt'])
  assert.deepEqual(queue.getSnapshot().items.map((item) => item.status), [
    'completed',
    'failed',
    'queued',
  ])

  failTwo = false
  await queue.retryRemaining(runner)
  assert.deepEqual(calls, ['one.txt', 'two.txt', 'two.txt', 'three.txt'])
  assert.equal(queue.getSnapshot().completed, 3)
})

test('queue enforces count, size, and directory boundaries before work', () => {
  assert.throws(
    () => new ProjectWorkspaceImportQueue(100, 1).load([
      file('one.txt', '1'),
      file('two.txt', '2'),
    ]),
    (error) => error instanceof ProjectWorkspaceImportQueueError && error.code === 'file-count',
  )
  assert.throws(
    () => new ProjectWorkspaceImportQueue(1).load([file('large.txt', '12')]),
    (error) => error instanceof ProjectWorkspaceImportQueueError && error.code === 'file-size',
  )
  assert.throws(
    () => new ProjectWorkspaceImportQueue(100).load([file('nested.txt', '1', 'dir/nested.txt')]),
    (error) => error instanceof ProjectWorkspaceImportQueueError && error.code === 'directory',
  )
})

test('cancel aborts the current file and retains later files for retry', async () => {
  const queue = new ProjectWorkspaceImportQueue(100)
  queue.load([file('one.txt', '1'), file('two.txt', '2')])
  const run = queue.run((_value, signal) => new Promise((resolve, reject) => {
    signal.addEventListener('abort', () => reject(new DOMException('cancelled', 'AbortError')))
    setTimeout(resolve, 1_000)
  }))
  await new Promise((resolve) => setTimeout(resolve, 0))
  queue.cancelCurrent()
  await run

  assert.deepEqual(queue.getSnapshot().items.map((item) => item.status), ['failed', 'queued'])
  assert.equal(queue.getSnapshot().items[0].error, 'Cancelled.')
})
