/** Adapted AppHeader title/action composition, OpenAgents Apache-2.0.
 * Explicit props replace donor global stores, portals and onboarding inference. */
import { Button } from '@/components/ui/button'
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuSeparator, DropdownMenuTrigger } from '@/components/ui/dropdown-menu'
import type { WorkbenchMode, WorkDestination } from '@/lib/workbench-view-state'

export function PdoContextHeader({ mode, projectName, title, hasWork, focused, focus, onFocus, onReset, onReturn, onTool }: {
  mode: WorkbenchMode; projectName: string; title?: string; hasWork: boolean; focused: boolean
  focus: 'conversation' | 'work'; onFocus: (focus: 'conversation' | 'work') => void
  onReset: () => void
  onReturn: () => void
  onTool: (tool: WorkDestination) => void
}) {
  return (
    <header className="flex h-12 min-w-0 shrink-0 items-center gap-2 border-b border-border bg-background px-3" data-testid="context-header">
      <div className="flex min-w-0 flex-1 items-baseline gap-1.5 text-sm">
        <span className="max-w-[45%] truncate text-muted-foreground" title={projectName}>{projectName}</span>
        {title ? <>
          <span aria-hidden="true" className="text-muted-foreground">/</span>
          <h1 className="min-w-0 truncate font-medium">{mode === 'computer' ? 'Workspace settings' : title}</h1>
        </> : null}
      </div>
      {mode === 'computer' ? <Button size="sm" variant="outline" onClick={onReturn}>Back to thread</Button> : (
        <DropdownMenu>
          <DropdownMenuTrigger asChild><Button size="sm" variant="outline">Thread tools</Button></DropdownMenuTrigger>
          <DropdownMenuContent align="end">
            <DropdownMenuItem onClick={() => onTool('none')}>Conversation</DropdownMenuItem>
            <DropdownMenuItem onClick={() => onTool('agents')}>Participants</DropdownMenuItem>
            <DropdownMenuItem onClick={() => onTool('activity')}>File inspection activity</DropdownMenuItem>
            <DropdownMenuItem onClick={() => onTool('browser')}>Browser</DropdownMenuItem>
            <DropdownMenuSeparator />
            <DropdownMenuItem onClick={() => onTool('files')}>Working folder</DropdownMenuItem>
            <DropdownMenuItem onClick={() => onTool('image')}>Images</DropdownMenuItem>
          </DropdownMenuContent>
        </DropdownMenu>
      )}
      {mode === 'workspace' && hasWork && <div role="group" aria-label="View actions" className="flex shrink-0 items-center gap-1">
        {focused ? <>
          <Button size="sm" variant={focus === 'conversation' ? 'secondary' : 'ghost'} onClick={() => onFocus('conversation')} aria-pressed={focus === 'conversation'}>Conversation</Button>
          <Button size="sm" variant={focus === 'work' ? 'secondary' : 'ghost'} onClick={() => onFocus('work')} aria-pressed={focus === 'work'}>Work</Button>
        </> : <Button size="sm" variant="ghost" onClick={onReset} aria-label="Reset conversation width to 60%">Reset split</Button>}
      </div>}
    </header>
  )
}
