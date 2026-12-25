import type { ReactNode } from 'react'

import { Badge } from '@/components/ui/badge'

/** Category pill in the Lia / JWC Library skill look, built on PDO's Badge. */
export function SkillCategoryPill({ children }: { children: ReactNode }) {
  return (
    <Badge
      variant="outline"
      className="rounded-full border-border bg-accent px-2 py-0.5 font-mono text-[10.5px] font-normal text-primary"
    >
      {children}
    </Badge>
  )
}

/** Related tag pill in the Lia / JWC Library skill look, built on PDO's Badge. */
export function SkillTagPill({ children }: { children: ReactNode }) {
  return (
    <Badge
      variant="outline"
      className="rounded-full border-border bg-muted px-2 py-0.5 font-mono text-[10.5px] font-normal text-muted-foreground"
    >
      {children}
    </Badge>
  )
}
