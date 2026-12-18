// Adapted from the OpenAgents launcher AgentIcon.tsx (MIT package).
import { cn } from '@/lib/cn'

const bare = new Set(['antigravity', 'codearts', 'codex', 'deepseek', 'gemini', 'goose', 'nanoclaw', 'openclaw', 'qwen-code'])

export function AgentIcon({ icon, size = 24 }: { icon: string | undefined; size?: number }) {
  const slug = icon && /^[a-z0-9-]+$/.test(icon) ? icon : 'default'
  const src = '/openagents-add-agent/' + slug + '.svg'
  const mark = bare.has(slug) ? Math.round(size * 0.8) : size

  return (
    <span aria-hidden="true" className={cn(
      'inline-flex shrink-0 items-center justify-center overflow-hidden',
      !bare.has(slug) && 'ring-1 ring-[color:var(--effect-hairline-ring)]',
      size >= 48 ? 'rounded-xl' : size >= 32 ? 'rounded-lg' : 'rounded-md',
    )} style={{ width: size, height: size }}>
      {slug === 'goose'
        ? <span className="bg-foreground" style={{ width: mark, height: mark, mask: 'url(' + src + ') center / contain no-repeat' }} />
        : <img src={src} width={mark} height={mark} alt="" />}
    </span>
  )
}
