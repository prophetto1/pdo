import { type FormEvent, useEffect, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  AlertTriangle,
  CheckCircle2,
  Clock3,
  FileText,
  Play,
  Save,
} from 'lucide-react'
import { AppShell } from '@/components/layout/AppShell'
import { PageFrame, PageHeader, PageSection } from '@/components/layout/PageLayout'
import { Sheet } from '@/components/layout/Sheet'
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { ScrollArea } from '@/components/ui/scroll-area'
import { Skeleton } from '@/components/ui/skeleton'
import { Spinner } from '@/components/ui/spinner'
import { Switch } from '@/components/ui/switch'
import { TooltipProvider } from '@/components/ui/tooltip'
import { typographyStyle } from '@/lib/design-system'
import {
  getResponseCaptureStatus,
  runResponseCapture,
  saveResponseCaptureSettings,
  type ResponseCaptureRunResult,
} from '@/lib/local-environment-api'
import { notify } from '@/lib/notify'
import { errorMessage } from '@/lib/pdo-api'


const RESPONSE_CAPTURE_QUERY_KEY = ['local-environment', 'response-capture'] as const
const NUMBER_FORMATTER = new Intl.NumberFormat()
const COMPLETED_AT_FORMATTER = new Intl.DateTimeFormat(undefined, {
  dateStyle: 'medium',
  timeStyle: 'medium',
})

type CaptureDraft = {
  enabled: boolean
  minimumFinalLines: number
  destination: string
}

const EMPTY_DRAFT: CaptureDraft = {
  enabled: false,
  minimumFinalLines: 200,
  destination: '',
}

function PathRow({ label, value }: { label: string; value: string }) {
  return (
    <div className="grid min-w-0 gap-1 border-b border-border/60 px-4 py-3 last:border-b-0 sm:grid-cols-[132px_minmax(0,1fr)] sm:items-start sm:gap-4">
      <dt className="text-xs font-medium text-muted-foreground">{label}</dt>
      <dd className="min-w-0 break-all font-mono text-xs leading-5 text-foreground">
        {value}
      </dd>
    </div>
  )
}

function RunMetric({ label, value }: { label: string; value: number }) {
  return (
    <div className="min-w-0 px-3 py-3 sm:px-4">
      <dt className="text-[11px] font-medium uppercase tracking-wide text-muted-foreground">
        {label}
      </dt>
      <dd className="mt-1 text-lg font-semibold tabular-nums tracking-tight">
        {NUMBER_FORMATTER.format(value)}
      </dd>
    </div>
  )
}

function formatCompletedAt(value: string) {
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return value
  return COMPLETED_AT_FORMATTER.format(date)
}

export default function LocalEnvironmentPage() {
  const queryClient = useQueryClient()
  const [draft, setDraft] = useState<CaptureDraft>(EMPTY_DRAFT)
  const [lastRun, setLastRun] = useState<ResponseCaptureRunResult | null>(null)

  const settingsQuery = useQuery({
    queryKey: RESPONSE_CAPTURE_QUERY_KEY,
    queryFn: getResponseCaptureStatus,
  })

  useEffect(() => {
    if (!settingsQuery.data) return
    setDraft({
      enabled: settingsQuery.data.enabled,
      minimumFinalLines: settingsQuery.data.minimum_final_lines,
      destination: settingsQuery.data.destination,
    })
  }, [settingsQuery.data])

  const saved = settingsQuery.data
  const isDirty = saved
    ? draft.enabled !== saved.enabled
      || draft.minimumFinalLines !== saved.minimum_final_lines
      || draft.destination.trim() !== saved.destination
    : false

  const draftIsValid =
    Number.isInteger(draft.minimumFinalLines)
    && draft.minimumFinalLines >= 1
    && draft.minimumFinalLines <= 10_000
    && draft.destination.trim().length > 0

  const saveMutation = useMutation({
    mutationFn: saveResponseCaptureSettings,
    onSuccess: (saved) => {
      queryClient.setQueryData(RESPONSE_CAPTURE_QUERY_KEY, saved)
      notify.success('Local response-capture settings saved.')
    },
  })

  const runMutation = useMutation({
    mutationFn: runResponseCapture,
    onSuccess: (result) => {
      setLastRun(result)
      void queryClient.invalidateQueries({ queryKey: RESPONSE_CAPTURE_QUERY_KEY })
      if (result.skipped_reason === 'disabled') {
        notify.info('Response capture is disabled.')
      } else if (result.skipped_reason === 'source_missing') {
        notify.warning('The local Codex sessions directory was not found.')
      } else if (result.conflicts > 0) {
        notify.warning('Capture completed with files PDO would not overwrite.')
      } else {
        notify.success(
          result.captured === 1
            ? 'Captured 1 completed response.'
            : `Captured ${result.captured} completed responses.`,
        )
      }
    },
  })

  const submitSettings = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    if (!draftIsValid) return
    saveMutation.mutate({
      enabled: draft.enabled,
      minimum_final_lines: draft.minimumFinalLines,
      destination: draft.destination.trim(),
    })
  }

  const operationError = saveMutation.error ?? runMutation.error
  const savedCaptureEnabled = settingsQuery.data?.enabled ?? false

  return (
    <TooltipProvider delayDuration={150}>
      <AppShell stageVariant="workbench-columns">
        <Sheet className="min-h-0 min-w-0 flex-1">
          <ScrollArea className="min-h-0 flex-1" viewportClassName="min-h-0">
            <PageFrame pageId="local-environment" data-testid="local-environment-page">
              <PageHeader
                title="Local environment"
                eyebrow="This device"
                description="Workstation settings owned by this PDO runtime. They do not sync to an organization or project."
                actions={<Badge className="gap-1.5" variant="outline">
                    <span aria-hidden="true" className="size-1.5 rounded-full bg-emerald-500" />
                    Loopback runtime
                  </Badge>}
              />

              {settingsQuery.isPending ? (
                <section aria-label="Loading local environment" className="grid gap-3">
                  <Skeleton className="h-28 rounded-lg" />
                  <Skeleton className="h-80 rounded-lg" />
                </section>
              ) : settingsQuery.isError ? (
                <Alert variant="destructive">
                  <AlertTriangle aria-hidden="true" />
                  <AlertTitle>Local environment unavailable</AlertTitle>
                  <AlertDescription>
                    <p>{errorMessage(settingsQuery.error)}</p>
                    <Button
                      className="mt-2 h-10"
                      onClick={() => void settingsQuery.refetch()}
                      type="button"
                      variant="outline"
                    >
                      Try again
                    </Button>
                  </AlertDescription>
                </Alert>
              ) : (
                <PageSection
                  aria-labelledby="response-capture-title"
                  treatment="contained"
                >
                  <div className="border-b border-border px-4 py-4 sm:px-5">
                    <div className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
                      <div className="min-w-0">
                        <div className="flex items-center gap-2">
                          <FileText aria-hidden="true" className="size-4 text-muted-foreground" />
                          <h2 id="response-capture-title" className="text-sm font-semibold">
                            Response capture
                          </h2>
                        </div>
                        <p className="mt-1 max-w-2xl text-sm leading-6 text-muted-foreground">
                          Preserve completed Codex final answers that meet a line threshold as
                          Markdown. Commentary, tool output, and incomplete responses are ignored.
                        </p>
                      </div>
                      <Badge variant={settingsQuery.data.enabled ? 'secondary' : 'outline'}>
                        {settingsQuery.data.enabled ? 'Enabled' : 'Disabled'}
                      </Badge>
                    </div>
                  </div>

                  <dl className="bg-muted/30">
                    <PathRow label="PDO home" value={settingsQuery.data.paths.pdo_home} />
                    <PathRow label="Settings file" value={settingsQuery.data.paths.config_file} />
                    <PathRow label="Transcript source" value={settingsQuery.data.paths.codex_sessions} />
                  </dl>

                  <form onSubmit={submitSettings}>
                    <div className="divide-y divide-border">
                      <div className="grid gap-3 px-4 py-4 sm:grid-cols-[minmax(0,1fr)_auto] sm:items-center sm:px-5">
                        <div>
                          <Label htmlFor="response-capture-enabled">Enabled</Label>
                          <p className="mt-1 text-xs leading-5 text-muted-foreground">
                            Master stop for manual capture. When off, PDO does not scan transcripts.
                          </p>
                        </div>
                        <div className="flex min-h-10 items-center sm:justify-end">
                          <Switch
                            checked={draft.enabled}
                            id="response-capture-enabled"
                            onCheckedChange={(enabled) => {
                              setDraft((current) => ({ ...current, enabled }))
                            }}
                          />
                        </div>
                      </div>

                      <div className="grid gap-3 px-4 py-4 sm:grid-cols-[minmax(0,1fr)_220px] sm:items-center sm:px-5">
                        <div>
                          <Label htmlFor="response-capture-minimum-lines">
                            Minimum final lines
                          </Label>
                          <p className="mt-1 text-xs leading-5 text-muted-foreground">
                            A completed final answer must have at least this many lines.
                          </p>
                        </div>
                        <Input
                          aria-invalid={
                            draft.minimumFinalLines < 1 || draft.minimumFinalLines > 10_000
                          }
                          className="h-10 tabular-nums"
                          id="response-capture-minimum-lines"
                          max={10_000}
                          min={1}
                          onChange={(event) => {
                            setDraft((current) => ({
                              ...current,
                              minimumFinalLines: Number(event.currentTarget.value),
                            }))
                          }}
                          type="number"
                          value={draft.minimumFinalLines}
                        />
                      </div>

                      <div className="grid gap-3 px-4 py-4 sm:px-5">
                        <div>
                          <Label htmlFor="response-capture-destination">Destination</Label>
                          <p className="mt-1 text-xs leading-5 text-muted-foreground">
                            Absolute local directory for Markdown files and the capture index.
                          </p>
                        </div>
                        <Input
                          autoComplete="off"
                          className="h-10 font-mono text-xs"
                          id="response-capture-destination"
                          onChange={(event) => {
                            setDraft((current) => ({
                              ...current,
                              destination: event.currentTarget.value,
                            }))
                          }}
                          spellCheck={false}
                          value={draft.destination}
                        />
                      </div>
                    </div>

                    <div className="border-t border-border bg-muted/20 px-4 py-4 sm:px-5">
                      <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
                        <div className="flex min-w-0 items-start gap-2 text-xs leading-5 text-muted-foreground">
                          <Clock3 aria-hidden="true" className="mt-0.5 size-4 shrink-0" />
                          <p>
                            Manual in this first slice. No schedule, watcher, or login hook is
                            installed.
                          </p>
                        </div>
                        <div className="flex flex-col gap-2 min-[420px]:flex-row">
                          <Button
                            className="h-10"
                            disabled={!isDirty || !draftIsValid || saveMutation.isPending}
                            type="submit"
                            variant="outline"
                          >
                            {saveMutation.isPending ? <Spinner /> : <Save aria-hidden="true" />}
                            Save settings
                          </Button>
                          <Button
                            className="h-10"
                            disabled={
                              !savedCaptureEnabled
                              || isDirty
                              || runMutation.isPending
                              || saveMutation.isPending
                            }
                            onClick={() => runMutation.mutate()}
                            type="button"
                          >
                            {runMutation.isPending ? <Spinner /> : <Play aria-hidden="true" />}
                            Run capture now
                          </Button>
                        </div>
                      </div>
                      {isDirty ? (
                        <p className="mt-2 text-xs text-muted-foreground">
                          Save these changes before running capture.
                        </p>
                      ) : !savedCaptureEnabled ? (
                        <p className="mt-2 text-xs text-muted-foreground">
                          Enable and save response capture before running it.
                        </p>
                      ) : null}
                    </div>
                  </form>

                  {operationError ? (
                    <Alert className="m-4 sm:m-5" variant="destructive">
                      <AlertTriangle aria-hidden="true" />
                      <AlertTitle>Operation did not complete</AlertTitle>
                      <AlertDescription>{errorMessage(operationError)}</AlertDescription>
                    </Alert>
                  ) : null}

                  {lastRun ? (
                    <section aria-live="polite" className="border-t border-border" data-testid="response-capture-last-run">
                      <div className="flex flex-col gap-2 px-4 py-4 sm:flex-row sm:items-center sm:justify-between sm:px-5">
                        <div>
                          <div className="flex items-center gap-2">
                            <CheckCircle2 aria-hidden="true" className="size-4 text-muted-foreground" />
                            <h3 className="text-sm font-semibold">Last manual run</h3>
                          </div>
                          <p className="mt-1 text-xs text-muted-foreground">
                            {formatCompletedAt(lastRun.completed_at)}
                          </p>
                        </div>
                        {lastRun.skipped_reason ? (
                          <Badge variant="outline">
                            {lastRun.skipped_reason === 'disabled'
                              ? 'Skipped: disabled'
                              : 'Skipped: source missing'}
                          </Badge>
                        ) : (
                          <Badge variant="secondary">Completed</Badge>
                        )}
                      </div>
                      <dl className="grid grid-cols-2 divide-x divide-y divide-border border-t border-border sm:grid-cols-4 sm:divide-y-0">
                        <RunMetric label="Files scanned" value={lastRun.files_scanned} />
                        <RunMetric label="Qualifying" value={lastRun.qualifying} />
                        <RunMetric label="Captured" value={lastRun.captured} />
                        <RunMetric label="Already saved" value={lastRun.already_captured} />
                      </dl>
                      {lastRun.parse_errors > 0 || lastRun.conflicts > 0 ? (
                        <div className="flex items-start gap-2 border-t border-border px-4 py-3 text-xs leading-5 text-muted-foreground sm:px-5">
                          <AlertTriangle aria-hidden="true" className="mt-0.5 size-4 shrink-0" />
                          <p>
                            {lastRun.parse_errors} parse error(s); {lastRun.conflicts} file
                            conflict(s). Existing files were not overwritten.
                          </p>
                        </div>
                      ) : null}
                    </section>
                  ) : null}
                </PageSection>
              )}
            </PageFrame>
          </ScrollArea>
        </Sheet>
      </AppShell>
    </TooltipProvider>
  )
}
