import { create } from 'zustand'

type ShellUiState = {
  railExpanded: boolean
  railInitialized: boolean
  initializeRail: (defaultExpanded: boolean) => void
  setRailExpanded: (expanded: boolean) => void
  reset: () => void
}

const initialShellUiState = {
  railExpanded: false,
  railInitialized: false,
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
  setRailExpanded: (railExpanded) => set({ railExpanded, railInitialized: true }),
  reset: () => set(initialShellUiState),
}))

export function resetShellUiStore() {
  useShellUiStore.getState().reset()
}
