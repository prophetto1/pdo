import { useEffect, useState } from 'react'

function currentAnimationState() {
  if (typeof document === 'undefined' || typeof window === 'undefined') return false
  return document.visibilityState === 'visible'
    && !window.matchMedia('(prefers-reduced-motion: reduce)').matches
}

export function useOrbAnimationEnabled() {
  const [enabled, setEnabled] = useState(currentAnimationState)

  useEffect(() => {
    const motion = window.matchMedia('(prefers-reduced-motion: reduce)')
    const update = () => setEnabled(currentAnimationState())
    document.addEventListener('visibilitychange', update)
    motion.addEventListener('change', update)
    update()
    return () => {
      document.removeEventListener('visibilitychange', update)
      motion.removeEventListener('change', update)
    }
  }, [])

  return enabled
}
