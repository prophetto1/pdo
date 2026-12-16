import { memo } from 'react'
import { cjk } from '@streamdown/cjk'
import { code } from '@streamdown/code'
import { math } from '@streamdown/math'
import { mermaid } from '@streamdown/mermaid'
import { Streamdown, type Components } from 'streamdown'
import { cn } from '@/lib/cn'

/* OpenAgents' markdown reader (workspace/frontend/components/chat/markdown-content.tsx
 * at commit 4d8890c382ae0951ee29090ace8d292232099a3c, Apache-2.0) is
 * react-markdown/remark-gfm. PDO uses its installed Streamdown renderer with
 * the same plugin set as ai-elements/message.tsx, in static mode with raw HTML
 * skipped. Remote images are suppressed by default: a private Markdown asset
 * must not beacon to a third-party URL just by being opened. Inline data
 * rasters are still shown; otherwise the image's alt text is kept. Browser
 * parity (GFM tables/task lists, inert HTML, no remote image request) is
 * covered by the P1 browser fixture. */

const streamdownPlugins = { cjk, code, math, mermaid }

function SafeMarkdownImage({ src, alt }: { src?: string; alt?: string }) {
  const source = typeof src === 'string' ? src : ''
  if (/^data:image\/(png|jpeg|gif|webp);base64,/i.test(source)) {
    return (
      // eslint-disable-next-line @next/next/no-img-element
      <img
        src={source}
        alt={alt ?? ''}
        loading="lazy"
        decoding="async"
        referrerPolicy="no-referrer"
        className="max-w-full"
      />
    )
  }
  return (
    <span role="img" aria-label={alt ?? ''} className="text-muted-foreground">
      [{alt || 'image'}]
    </span>
  )
}

const markdownComponents: Components = {
  img: ({ src, alt }) => (
    <SafeMarkdownImage
      src={typeof src === 'string' ? src : undefined}
      alt={typeof alt === 'string' ? alt : undefined}
    />
  ),
}

export const MarkdownContent = memo(function MarkdownContent({
  content,
  className,
}: {
  content: string
  className?: string
}) {
  return (
    <Streamdown
      className={cn(
        'block w-full min-w-0 max-w-full [overflow-wrap:anywhere] [word-break:break-word] [&>*:first-child]:mt-0 [&>*:last-child]:mb-0 [&_code]:break-all [&_pre]:max-w-full [&_pre]:overflow-x-auto',
        className,
      )}
      mode="static"
      skipHtml
      components={markdownComponents}
      plugins={streamdownPlugins}
    >
      {content}
    </Streamdown>
  )
})
