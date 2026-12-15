interface ActivationWindow extends Window {
  takePdoOwnerActivation?: () => string | null
}

// The document scrubbed the fragment before loading the app. Keep the grant in this tab only.
let activation: string | null = null
const subscribers = new Set<() => void>()

function update(value: string | null) {
  activation = value
  for (const notify of subscribers) notify()
}

export function pendingHostedOwnerActivation() {
  return activation
}

export function clearHostedOwnerActivation() {
  update(null)
}

export function subscribeHostedOwnerActivation(listener: () => void) {
  subscribers.add(listener)
  return () => { subscribers.delete(listener) }
}

if (typeof window !== 'undefined') {
  const receive = () => update((window as ActivationWindow).takePdoOwnerActivation?.() ?? null)
  receive()
  window.addEventListener('pdo-owner-activation', receive)
  window.addEventListener('pagehide', clearHostedOwnerActivation)
}
