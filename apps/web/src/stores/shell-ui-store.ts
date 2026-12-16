import { create } from 'zustand'

type ShellUiState = {
  railExpanded: boolean
  railInitialized: boolean
  threadsRailInitialized: boolean
  initializeRail: (defaultExpanded: boolean) => void
  initializeThreadsRail: () => void
  setRailExpanded: (expanded: boolean) => void
  reset: () => void
}

const initialShellUiState = {
  railExpanded: false,
  railInitialized: false,
  threadsRailInitialized: false,
}

export const useShellUiStore = create<ShellUiState>((set) => ({
  ...initialShellUiState,
  initializeRail: (defaultExpanded) => {
    set((state) => (
      state.railInitialized
        ? state
        : { railExpanded: defaultExpanded, railInitialized: true }
    ))
  },
  initializeThreadsRail: () => set((state) => state.threadsRailInitialized
    ? state
    : { railExpanded: false, railInitialized: true, threadsRailInitialized: true }),
  setRailExpanded: (railExpanded) => set({ railExpanded, railInitialized: true }),
  reset: () => set(initialShellUiState),
}))

export function resetShellUiStore() {
  useShellUiStore.getState().reset()
}
