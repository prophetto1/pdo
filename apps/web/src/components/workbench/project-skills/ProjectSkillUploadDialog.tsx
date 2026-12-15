/**
 * Upload a project skill.
 *
 * Port of OpenAgents `workspace/frontend/components/skills/upload-skill-dialog.tsx`
 * (Apache-2.0, commit 4d8890c382ae0951ee29090ace8d292232099a3c): a file picker,
 * an id and name derived from the file name, and a short description. The
 * Markdown file is stored as the project's skill version content.
 *
 * Deliberately absent, matching the donor: category, tags, version and changelog
 * are not upload-time fields.
 */
import { useCallback, useState } from 'react'
import { AlertCircle, Upload } from 'lucide-react'

import { Alert, AlertDescription } from '@/components/ui/alert'
import { Button } from '@/components/ui/button'
import {
  Dialog,
  DialogContent,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { Field, FieldError, FieldGroup, FieldLabel } from '@/components/ui/field'
import { Input } from '@/components/ui/input'
import { Spinner } from '@/components/ui/spinner'
import { Textarea } from '@/components/ui/textarea'
import { useCreateProjectSkill } from '@/hooks/use-project-skills'
import { errorMessage } from '@/lib/pdo-api'
import { SkillFileField } from './SkillFileField'

/** Donor regex, unchanged: `skill-utils.ts` CUSTOM_SKILL_ID_RE. */
const CUSTOM_SKILL_ID_RE = /^[a-zA-Z0-9][a-zA-Z0-9._-]*$/

/** Donor deriveSkillId: stem of the file name, unsafe runs collapsed to '-'. */
function deriveSkillId(filename: string): string {
  const stem = filename.replace(/\.[^.]+$/, '')
  return (
    stem.replace(/[^a-zA-Z0-9._-]+/g, '-').replace(/^[-._]+|[-._]+$/g, '').slice(0, 64) ||
    'custom-skill'
  )
}

export function ProjectSkillUploadDialog({
  organizationPublicId,
  projectPublicId,
  open,
  onOpenChange,
}: {
  organizationPublicId: string
  projectPublicId: string
  open: boolean
  onOpenChange: (open: boolean) => void
}) {
  const create = useCreateProjectSkill(organizationPublicId, projectPublicId)
  const [file, setFile] = useState<File | null>(null)
  const [id, setId] = useState('')
  const [name, setName] = useState('')
  const [description, setDescription] = useState('')
  const [submitting, setSubmitting] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const reset = useCallback(() => {
    setFile(null)
    setId('')
    setName('')
    setDescription('')
    setError(null)
    setSubmitting(false)
  }, [])

  const onPickFile = (picked: File | null) => {
    setError(null)
    setFile(picked)
    if (picked) {
      setId(deriveSkillId(picked.name))
      setName(picked.name.replace(/\.[^.]+$/, ''))
    }
  }

  const markdownFile = file?.name.toLowerCase().endsWith('.md') ?? false
  const idValid = CUSTOM_SKILL_ID_RE.test(id)
  const canSubmit = markdownFile && idValid && !submitting
  const fileInvalid = !!file && !markdownFile
  const idInvalid = id !== '' && !idValid

  const submit = async () => {
    if (!file || !canSubmit) return
    setSubmitting(true)
    setError(null)
    try {
      const content = await file.text()
      await create.mutateAsync({
        name: name.trim() || id.trim(),
        slug: id.trim(),
        summary: description.trim(),
        content,
      })
      reset()
      onOpenChange(false)
    } catch (err) {
      setError(errorMessage(err))
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <Dialog
      open={open}
      onOpenChange={(next) => {
        if (!next) reset()
        onOpenChange(next)
      }}
    >
      <DialogContent className="sm:max-w-md">
        <DialogHeader>
          <DialogTitle>Upload skill</DialogTitle>
        </DialogHeader>

        <div className="grid gap-4">
          <FieldGroup className="gap-4">
            <Field data-invalid={fileInvalid || undefined}>
              <FieldLabel htmlFor="skill-upload-file">Skill file</FieldLabel>
              <SkillFileField
                id="skill-upload-file"
                file={file}
                onChange={onPickFile}
                invalid={fileInvalid}
              />
              {fileInvalid && <FieldError>Choose a Markdown (.md) file.</FieldError>}
            </Field>

            <Field data-invalid={idInvalid || undefined}>
              <FieldLabel htmlFor="skill-upload-id">Skill id</FieldLabel>
              <Input
                id="skill-upload-id"
                value={id}
                onChange={(event) => setId(event.target.value)}
                placeholder="contract-review"
                aria-invalid={idInvalid || undefined}
              />
              {idInvalid && (
                <FieldError>
                  Use letters, digits, dots, dashes or underscores, starting with a letter or digit.
                </FieldError>
              )}
            </Field>

            <Field>
              <FieldLabel htmlFor="skill-upload-name">Name</FieldLabel>
              <Input
                id="skill-upload-name"
                value={name}
                onChange={(event) => setName(event.target.value)}
                placeholder="Contract review"
              />
            </Field>

            <Field>
              <FieldLabel htmlFor="skill-upload-description">Description</FieldLabel>
              <Textarea
                id="skill-upload-description"
                value={description}
                onChange={(event) => setDescription(event.target.value)}
                rows={2}
                placeholder="What this skill makes the agent do."
                className="resize-none"
              />
            </Field>

            {error && (
              <Alert variant="destructive">
                <AlertCircle />
                <AlertDescription>{error}</AlertDescription>
              </Alert>
            )}
          </FieldGroup>
        </div>

        <DialogFooter>
          <Button variant="outline" onClick={() => onOpenChange(false)}>
            Cancel
          </Button>
          <Button onClick={submit} disabled={!canSubmit}>
            {submitting ? <Spinner data-icon="inline-start" /> : <Upload data-icon="inline-start" />}
            {submitting ? 'Uploading' : 'Upload'}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
