import { ToastProvider } from "../donor/apps/web/src/components/ui/toast";

/**
 * Mounts the shadcn/Base UI toast manager used by the copied Tasker surfaces.
 *
 * Tasker call sites publish directly through the shared manager, so this host
 * belongs once in Lia's application provider shell rather than once per task
 * surface.
 */
export function TaskerToaster() {
  return <ToastProvider position="bottom-right" />;
}
