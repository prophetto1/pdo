import type { ToastManagerPromiseOptions } from '@base-ui/react/toast'

import { toast, type ToastOptions } from '@/components/ui/toast'

/**
 * App-wide notification helper (#53 alerts). Call sites import this single stable
 * surface so rendering and behavior stay centralized.
 */
export const notify = {
  success: (message: string, options?: ToastOptions) =>
    toast.success(message, options),
  error: (message: string, options?: ToastOptions) =>
    toast.error(message, options),
  warning: (message: string, options?: ToastOptions) =>
    toast.warning(message, options),
  info: (message: string, options?: ToastOptions) =>
    toast.info(message, options),
  message: (message: string, options?: ToastOptions) =>
    toast.message(message, options),
  promise: <Value>(
    promise: Promise<Value>,
    options: ToastManagerPromiseOptions<Value, Record<string, unknown>>,
  ) => toast.promise(promise, options),
  dismiss: (id?: string) => toast.close(id),
}

export type Notify = typeof notify

// Dev-only affordance: lets a live :8800 check fire a toast without a UI trigger
// (the per-event wiring lands in follow-up #53 slices). Stripped from prod builds.
if (import.meta.env.DEV) {
  ;(window as unknown as { __notify?: Notify }).__notify = notify
}
