import assert from 'node:assert/strict'
import test from 'node:test'
import { ActiveContextWriteQueue, StaleActiveContextError } from './active-context-write-queue.ts'

function deferred<T>() {
  let resolve!: (value: T) => void
  let reject!: (reason?: unknown) => void
  const promise = new Promise<T>((res, rej) => { resolve = res; reject = rej })
  return { promise, resolve, reject }
}

test('room writes serialize and an org switch runs after an in-flight room write', async () => {
  let routeOrg: string | null = 'org_a'
  const queue = new ActiveContextWriteQueue({ currentRouteOrganization: () => routeOrg })
  const order: string[] = []
  const first = deferred<string>()
  const write = queue.enqueueContextWrite('org_a', async () => {
    order.push('room-start')
    const result = await first.promise
    order.push('room-finish')
    return result
  })
  await Promise.resolve()
  assert.deepEqual(order, ['room-start'])
  // The deliberate navigation has committed to the target organization's Projects registry before consumption.
  routeOrg = 'org_b'
  const switched = queue.enqueueOrganizationSwitch({
    organizationPublicId: 'org_b',
    isCurrent: () => true,
    dispatch: async () => {
      order.push('switch')
      return 'switched'
    },
  })
  first.resolve('room-account')
  assert.equal(await write, 'room-account')
  assert.equal(await switched, 'switched')
  assert.deepEqual(order, ['room-start', 'room-finish', 'switch'])
})

test('a queued old-room write is rejected after a switch starts; fresh authorized route writes still pass', async () => {
  let routeOrg: string | null = 'org_a'
  const queue = new ActiveContextWriteQueue({ currentRouteOrganization: () => routeOrg })
  const first = deferred<string>()
  let oldTaskRan = false
  const firstWrite = queue.enqueueContextWrite('org_a', () => first.promise)
  await Promise.resolve()
  // The target Projects route is committed before the controller consumes the intent.
  routeOrg = 'org_b'
  const switchTask = queue.enqueueOrganizationSwitch({
    organizationPublicId: 'org_b',
    isCurrent: () => true,
    dispatch: async () => 'switched',
  })
  // Captured before the switch executes, therefore it queues after the switch with the old generation.
  const staleWrite = queue.enqueueContextWrite('org_a', async () => {
    oldTaskRan = true
    return 'stale'
  })
  first.resolve('first')
  assert.equal(await firstWrite, 'first')
  assert.equal(await switchTask, 'switched')
  await assert.rejects(staleWrite, StaleActiveContextError)
  assert.equal(oldTaskRan, false)

  // A fresh authorized deep link into another organization is not permanently fenced by the last switch.
  routeOrg = 'org_c'
  const freshWrite = queue.enqueueContextWrite('org_c', async () => 'fresh')
  assert.equal(await freshWrite, 'fresh')
})

test('a valid fresh route entry into a different authorized organization can set a room context', async () => {
  let routeOrg: string | null = 'org_b'
  const queue = new ActiveContextWriteQueue({ currentRouteOrganization: () => routeOrg })
  const switchTask = queue.enqueueOrganizationSwitch({
    organizationPublicId: 'org_b',
    isCurrent: () => true,
    dispatch: async () => 'switched',
  })
  assert.equal(await switchTask, 'switched')
  routeOrg = 'org_a'
  assert.equal(await queue.enqueueContextWrite('org_a', async () => 'back-on-a'), 'back-on-a')
})

test('a cancelled or superseded switch intent does not bump the generation or dispatch', async () => {
  let routeOrg: string | null = 'org_a'
  const queue = new ActiveContextWriteQueue({ currentRouteOrganization: () => routeOrg })
  let dispatched = false
  const blocked = queue.enqueueOrganizationSwitch({
    organizationPublicId: 'org_b',
    isCurrent: () => false,
    dispatch: async () => { dispatched = true; return 'bad' },
  })
  await assert.rejects(blocked, StaleActiveContextError)
  assert.equal(dispatched, false)
  assert.equal(await queue.enqueueContextWrite('org_a', async () => 'still-a'), 'still-a')
})

test('a switch requires the live route organization at dispatch', async () => {
  let routeOrg: string | null = 'org_c'
  const queue = new ActiveContextWriteQueue({ currentRouteOrganization: () => routeOrg })
  let dispatched = false
  await assert.rejects(
    queue.enqueueOrganizationSwitch({
      organizationPublicId: 'org_b',
      isCurrent: () => true,
      dispatch: async () => { dispatched = true; return 'bad' },
    }),
    StaleActiveContextError,
  )
  assert.equal(dispatched, false)
})

test('route-mismatched context writes reject while fresh route writes run; failed and aborted work releases the queue', async () => {
  let routeOrg: string | null = 'org_b'
  const queue = new ActiveContextWriteQueue({ currentRouteOrganization: () => routeOrg })
  let ran = false
  await assert.rejects(queue.enqueueContextWrite('org_a', async () => {
    ran = true
    return 'wrong'
  }), StaleActiveContextError)
  assert.equal(ran, false)
  await assert.rejects(queue.enqueueContextWrite('org_b', async () => { throw new Error('boom') }), /boom/)
  assert.equal(await queue.enqueueContextWrite('org_b', async () => 'ok'), 'ok')
  const controller = new AbortController()
  controller.abort()
  let abortedRan = false
  await assert.rejects(queue.enqueueContextWrite('org_b', async () => {
    abortedRan = true
    return 'aborted'
  }, controller.signal))
  assert.equal(abortedRan, false)
  assert.equal(await queue.enqueueContextWrite('org_b', async () => 'after-abort'), 'after-abort')
})
