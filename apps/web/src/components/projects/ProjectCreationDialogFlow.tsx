'use client'

import { useEffect, useRef, useState } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { useNavigate } from 'react-router'

import {
  NewProjectReviewDialog,
  projectNameFromLocalPath,
  type NewProjectReviewInput,
} from '@/components/projects/NewProjectReviewDialog'
import { SelectWorkingFolderDialog } from '@/components/projects/SelectWorkingFolderDialog'
import { projectLibraryRoute } from '@/lib/app-routes'
import { notify } from '@/lib/notify'
import { PdoApiError } from '@/lib/pdo-api'
import {
  executeProjectFolderPlan,
  planProjectFolder,
  type Project,
  type ProjectCreateResponse,
  type ProjectFolderPlan,
} from '@/lib/projects-client'
import { QUERY_KEYS } from '@/lib/query-policy'

type ProjectCreationDialogFlowProps = {
  existingProject?: Project | null
  onOpenChange: (open: boolean) => void
  open: boolean
  organizationPublicId: string
}

type PlanRequest = {
  attempt: number
  formErrorOnSuccess?: string
  localPath: string
  suggestedName: string
}

type CommandRequest = {
  input: NewProjectReviewInput
  plan: ProjectFolderPlan
}

const RECOVERABLE_PROJECT_FOLDER_ERROR_CODES = new Set([
  'project_folder_plan_changed',
  'project_index_commit_failed',
  'project_repository_conflict',
  'repository_attachment_commit_failed',
])

function shouldRefreshProjectFolderPlan(error: unknown): boolean {
  return error instanceof PdoApiError
    && typeof error.code === 'string'
    && RECOVERABLE_PROJECT_FOLDER_ERROR_CODES.has(error.code)
}

function projectFolderSuccessMessage(result: ProjectCreateResponse) {
  const operationMessage = {
    adopted: 'Project folder adopted.',
    created: 'Project created.',
    initialized: 'Project folder initialized.',
    opened: 'Project opened.',
    reconnected: 'Project folder reconnected.',
    repaired: 'Project folder repaired.',
  }[result.operation]
  return result.access_restored
    ? `Project access restored. ${operationMessage}`
    : operationMessage
}

/**
 * Shared folder lifecycle flow for both New Project and an existing project's
 * Locate/Attach action. The folder plan is read-only; only the reviewed command
 * may create, open, reconnect, initialize, repair, or adopt.
 */
export function ProjectCreationDialogFlow({
  existingProject = null,
  onOpenChange,
  open,
  organizationPublicId,
}: ProjectCreationDialogFlowProps) {
  const navigate = useNavigate()
  const queryClient = useQueryClient()
  const transitioningToReview = useRef(false)
  const planAttempt = useRef(0)
  const [reviewOpen, setReviewOpen] = useState(false)
  const [reviewPath, setReviewPath] = useState<string | null>(null)
  const [reviewPlan, setReviewPlan] = useState<ProjectFolderPlan | null>(null)
  const [reviewSuggestedName, setReviewSuggestedName] = useState('')
  const [reviewFormError, setReviewFormError] = useState<string | null>(null)

  useEffect(() => {
    if (open) return
    planAttempt.current += 1
    transitioningToReview.current = false
    setReviewOpen(false)
    setReviewPath(null)
    setReviewPlan(null)
    setReviewSuggestedName('')
    setReviewFormError(null)
  }, [open])

  const planMutation = useMutation({
    mutationFn: ({ localPath }: PlanRequest) => planProjectFolder(organizationPublicId, {
      local_path: localPath,
      ...(existingProject ? { expected_project_id: existingProject.project_id } : {}),
    }),
    onSuccess: (plan, request) => {
      if (request.attempt !== planAttempt.current) return
      setReviewPath(plan.selected_path)
      setReviewPlan(plan)
      setReviewSuggestedName(plan.project?.name ?? request.suggestedName)
      setReviewFormError(request.formErrorOnSuccess ?? null)
    },
    onError: (error, request) => {
      if (request.attempt !== planAttempt.current) return
      setReviewPlan(null)
      setReviewFormError(
        request.formErrorOnSuccess
          ?? (error instanceof Error ? error.message : 'PDO could not inspect this project folder.'),
      )
    },
  })

  const lifecycleMutation = useMutation({
    mutationFn: ({ input, plan }: CommandRequest) => {
      if (!plan.allowed || plan.operation === 'blocked') {
        throw new Error(plan.message)
      }
      return executeProjectFolderPlan(organizationPublicId, {
        name: plan.project?.name ?? input.name,
        description: '',
        goals: '',
        local_path: plan.selected_path,
        expected_operation: plan.operation,
        ...(plan.project ? { expected_project_id: plan.project.project_id } : {}),
        plan_token: plan.plan_token,
      })
    },
    onSuccess: async (project) => {
      onOpenChange(false)
      notify.success(projectFolderSuccessMessage(project))
      await Promise.all([
        queryClient.invalidateQueries({
          queryKey: QUERY_KEYS.organization.projects(organizationPublicId),
        }),
        queryClient.invalidateQueries({
          queryKey: QUERY_KEYS.agentDefinitions.list(
            organizationPublicId,
            project.project_id,
          ),
        }),
      ])
      navigate(projectLibraryRoute({
        organizationPublicId,
        projectPublicId: project.project_id,
      }))
    },
    onError: async (error, request) => {
      await queryClient.invalidateQueries({
        queryKey: QUERY_KEYS.organization.projects(organizationPublicId),
      })
      const message = error instanceof Error
        ? error.message
        : 'The project folder operation failed.'
      const localPath = request.plan.selected_path
      setReviewPath(localPath)
      setReviewPlan(null)
      setReviewFormError(message)
      if (!shouldRefreshProjectFolderPlan(error)) return

      const attempt = planAttempt.current + 1
      const suggestedName = request.plan.project?.name ?? request.input.name
      planAttempt.current = attempt
      try {
        await planMutation.mutateAsync({
          attempt,
          formErrorOnSuccess: message,
          localPath,
          suggestedName,
        })
      } catch {
        // The planner mutation owns the refresh error shown in the review dialog.
      }
    },
  })

  function closeFlow() {
    planAttempt.current += 1
    onOpenChange(false)
  }

  function handleWorkingFolderSelected(path: string) {
    const trimmed = path.trim()
    if (!trimmed) return
    const attempt = planAttempt.current + 1
    const suggestedName = existingProject?.name ?? projectNameFromLocalPath(trimmed)
    planAttempt.current = attempt
    transitioningToReview.current = true
    setReviewPath(trimmed)
    setReviewPlan(null)
    setReviewSuggestedName(suggestedName)
    setReviewFormError(null)
    setReviewOpen(true)
    planMutation.mutate({ attempt, localPath: trimmed, suggestedName })
  }

  function handleFolderDialogOpenChange(nextOpen: boolean) {
    if (nextOpen) return
    if (transitioningToReview.current) {
      transitioningToReview.current = false
      return
    }
    closeFlow()
  }

  return (
    <>
      <SelectWorkingFolderDialog
        mode={existingProject?.pdo?.status === 'unavailable' ? 'recover' : 'attach'}
        onOpenChange={handleFolderDialogOpenChange}
        onPathSelected={handleWorkingFolderSelected}
        open={open && !reviewOpen}
        previousPath={existingProject?.local_path}
        projectFilesHref={existingProject && projectLibraryRoute({
          organizationPublicId,
          projectPublicId: existingProject.project_id,
        })}
        projectName={existingProject?.name}
      />

      <NewProjectReviewDialog
        formError={reviewFormError}
        isResolving={planMutation.isPending && reviewPlan === null && !reviewFormError}
        isSubmitting={lifecycleMutation.isPending}
        localPath={reviewPath}
        onCreate={async (input) => {
          setReviewFormError(null)
          if (!reviewPlan?.allowed || reviewPlan.operation === 'blocked') return
          await lifecycleMutation.mutateAsync({ input, plan: reviewPlan })
        }}
        onOpenChange={(nextOpen) => {
          if (!nextOpen && lifecycleMutation.isPending) return
          setReviewOpen(nextOpen)
          if (!nextOpen) closeFlow()
        }}
        open={open && reviewOpen}
        plan={reviewPlan}
        suggestedName={reviewSuggestedName}
      />
    </>
  )
}
