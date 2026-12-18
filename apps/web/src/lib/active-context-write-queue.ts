import { canonicalOrganizationPublicId } from './route-segments.ts'

/** Raised before transport when queued work no longer matches the live session route or switch generation. */
export class StaleActiveContextError extends Error {
  constructor(message = 'The active context changed before this request could be saved.') {
    super(message)
    this.name = 'StaleActiveContextError'
  }
}

export type ActiveContextWriteQueueOptions = {
  /** The authenticated organization resolved from the live browser route, or null outside an organization route. */
  currentRouteOrganization: () => string | null
}

/**
 * One session-scoped FIFO shared by active-context writes and deliberate active-organization switches.
 * Generation invalidation happens when a switch actually starts, so earlier in-flight room writes finish first
 * while later stale room work is rejected before transport.
 */
export class ActiveContextWriteQueue {
  private tail: Promise<void> = Promise.resolve()
  private generation = 0
  private readonly currentRouteOrganization: () => string | null

  constructor(options: ActiveContextWriteQueueOptions) {
    this.currentRouteOrganization = options.currentRouteOrganization
  }

  private enqueue<T>(task: () => Promise<T>): Promise<T> {
    const run = this.tail.then(task, task)
    this.tail = run.then(() => undefined, () => undefined)
    return run
  }

  private assertRouteOrganization(organizationPublicId: string) {
    const routeOrganization = this.currentRouteOrganization()
    if (!routeOrganization) return
    if (canonicalOrganizationPublicId(routeOrganization) !== canonicalOrganizationPublicId(organizationPublicId)) {
      throw new StaleActiveContextError('The route now belongs to a different organization.')
    }
  }

  enqueueContextWrite<T>(
    organizationPublicId: string,
    task: () => Promise<T>,
    signal?: AbortSignal,
  ): Promise<T> {
    const capturedGeneration = this.generation
    return this.enqueue(async () => {
      signal?.throwIfAborted()
      if (capturedGeneration !== this.generation) {
        throw new StaleActiveContextError('A deliberate organization switch superseded this room context write.')
      }
      this.assertRouteOrganization(organizationPublicId)
      signal?.throwIfAborted()
      return task()
    })
  }

  enqueueOrganizationSwitch<T>(input: {
    organizationPublicId: string
    isCurrent: () => boolean
    dispatch: () => Promise<T>
  }): Promise<T> {
    return this.enqueue(async () => {
      if (!input.isCurrent()) {
        throw new StaleActiveContextError('The organization-switch intent is no longer current.')
      }
      const routeOrganization = this.currentRouteOrganization()
      if (
        !routeOrganization
        || canonicalOrganizationPublicId(routeOrganization) !== canonicalOrganizationPublicId(input.organizationPublicId)
      ) {
        throw new StaleActiveContextError('The live route does not belong to the requested organization.')
      }
      if (!input.isCurrent()) {
        throw new StaleActiveContextError('The organization-switch intent changed before dispatch.')
      }
      // Bump only once the switch actually executes, after earlier FIFO room writes have drained.
      this.generation += 1
      return input.dispatch()
    })
  }
}
