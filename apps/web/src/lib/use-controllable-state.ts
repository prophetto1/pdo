import * as React from "react"

type UseControllableStateParams<T> = {
  prop?: T | undefined
  defaultProp?: T | undefined
  onChange?: (state: T) => void
}

/**
 * Local stand-in for `@radix-ui/react-use-controllable-state`.
 */
export function useControllableState<T>({
  prop,
  defaultProp,
  onChange = () => {},
}: UseControllableStateParams<T>): [T, React.Dispatch<React.SetStateAction<T>>] {
  const [uncontrolled, setUncontrolled] = React.useState(defaultProp as T)
  const isControlled = prop !== undefined
  const value = (isControlled ? prop : uncontrolled) as T

  const setValue = React.useCallback(
    (next: React.SetStateAction<T>) => {
      const resolved =
        typeof next === "function"
          ? (next as (prev: T) => T)(value)
          : next
      if (!isControlled) {
        setUncontrolled(resolved)
      }
      onChange(resolved)
    },
    [isControlled, onChange, value],
  )

  return [value, setValue]
}
