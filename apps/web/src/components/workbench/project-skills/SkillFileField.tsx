/**
 * A Markdown skill file picker drawn like an Input.
 *
 * Direct port of OpenAgents `workspace/frontend/components/skills/skill-file-field.tsx`
 * (Apache-2.0, commit 4d8890c382ae0951ee29090ace8d292232099a3c). The native file
 * input is visually hidden because its "Choose File / No file chosen" text follows
 * the browser's language, not ours; the label shows the prompt, then the file name
 * and its size once something is picked.
 */
import { Upload } from 'lucide-react'

import { cn } from '@/lib/cn'

function formatFileSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`
}

export function SkillFileField({
  id,
  file,
  onChange,
  invalid,
}: {
  id: string
  file: File | null
  onChange: (file: File | null) => void
  invalid?: boolean
}) {
  return (
    <label
      htmlFor={id}
      className={cn(
        'flex h-8 w-full min-w-0 cursor-pointer items-center gap-2 rounded-lg border border-input px-2.5 text-sm transition-colors hover:bg-muted/50 has-focus-visible:border-ring has-focus-visible:ring-3 has-focus-visible:ring-ring/50 dark:bg-input/30',
        invalid && 'border-destructive ring-3 ring-destructive/20',
      )}
    >
      <Upload className="size-4 shrink-0 text-muted-foreground" />
      <span className={cn('min-w-0 flex-1 truncate', !file && 'text-muted-foreground')}>
        {file ? file.name : 'Choose a .md file'}
      </span>
      {file && <span className="shrink-0 text-xs text-muted-foreground">{formatFileSize(file.size)}</span>}
      <input
        id={id}
        type="file"
        accept=".md"
        className="sr-only"
        aria-invalid={invalid || undefined}
        onChange={(event) => onChange(event.target.files?.[0] || null)}
      />
    </label>
  )
}
