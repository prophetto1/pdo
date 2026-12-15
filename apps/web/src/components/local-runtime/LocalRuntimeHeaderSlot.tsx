import { createContext, useContext, useMemo, useState, type ReactNode } from 'react'

const HeaderSlot = createContext<{
  element: HTMLDivElement | null
  attach: (element: HTMLDivElement | null) => void
} | null>(null)

export function RuntimeHeaderProvider({ children }: { children: ReactNode }) {
  const [element, attach] = useState<HTMLDivElement | null>(null)
  const slot = useMemo(() => ({ element, attach }), [element])
  return <HeaderSlot.Provider value={slot}>{children}</HeaderSlot.Provider>
}

export function useRuntimeHeaderElement() {
  return useContext(HeaderSlot)?.element
}

export function LocalRuntimeHeaderSlot() {
  const slot = useContext(HeaderSlot)
  return <div ref={slot?.attach} className="shrink-0 empty:hidden" />
}
