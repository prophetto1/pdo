'use client'

/*
 * JWC Workbench - workspace chat shell.
 *
 * Chat-primary scoped shell: one contextual sidebar, conversation and adjacent work.
 * Adapted retained-view behavior from OpenAgents ListPanel (Apache-2.0); see notices.
 * Existing
 * dock. Product agents are Postgres definitions (open via Agents menu / Agents
 * pages) with model complete + personal memory — not CLI launcher identity.
 */

import { type ComponentType, type CSSProperties, type FormEvent, type KeyboardEvent as ReactKeyboardEvent, type MouseEvent as ReactMouseEvent, type PointerEvent as ReactPointerEvent, type ReactNode, useCallback, useEffect, useMemo, useRef, useState, useSyncExternalStore } from 'react'
import { Navigate, useBlocker, useLocation, useNavigate, useParams, useSearchParams } from 'react-router'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Editor } from '@monaco-editor/react'
import { IconMessages } from '@tabler/icons-react'
import { PanelRight, Reply } from 'lucide-react'

import {
  Attachment,
  AttachmentPreview,
  AttachmentRemove,
  Attachments,
  type AttachmentData,
} from '@/components/ai-elements/attachments'
import {
  Conversation,
  ConversationContent,
  ConversationScrollButton,
} from '@/components/ai-elements/conversation'
import {
  FileTree,
  FileTreeFile,
  FileTreeFolder,
} from '@/components/ai-elements/file-tree'
import {
  Message,
  MessageContent,
  MessageResponse,
  type MessageResponseProps,
} from '@/components/ai-elements/message'
import {
  Reasoning,
  ReasoningContent,
  ReasoningTrigger,
} from '@/components/ai-elements/reasoning'
import {
  Source,
  Sources,
  SourcesContent,
  SourcesTrigger,
} from '@/components/ai-elements/sources'
import type { PromptInputMessage } from '@/components/ai-elements/prompt-input'
import {
  PromptInput,
  PromptInputActionAddAttachments,
  PromptInputActionAddScreenshot,
  PromptInputActionMenu,
  PromptInputActionMenuContent,
  PromptInputActionMenuTrigger,
  PromptInputBody,
  PromptInputHeader,
  PromptInputInlineEnd,
  PromptInputInlineStart,
  PromptInputSubmit,
  PromptInputTextarea,
  usePromptInputAttachments,
} from '@/components/ai-elements/prompt-input'
import { SpeechInput } from '@/components/ai-elements/speech-input'
import type { SpeechInputState } from '@/components/ai-elements/speech-input'
import {
  MicSelector,
  MicSelectorContent,
  MicSelectorEmpty,
  MicSelectorInput,
  MicSelectorItem,
  MicSelectorLabel,
  MicSelectorList,
  MicSelectorTrigger,
  MicSelectorValue,
} from '@/components/ai-elements/mic-selector'
import {
  Tool,
  ToolContent,
  ToolHeader,
  ToolInput,
  ToolOutput,
} from '@/components/ai-elements/tool'
import {
  Plan,
  PlanContent,
  PlanDescription,
  PlanHeader,
  PlanTitle,
  PlanTrigger,
} from '@/components/ai-elements/plan'
import {
  createComposerPlanSelectionStore,
  createComposerRoomMessageEnvelope,
  isPlanMessage,
  normalizeRoomAttachments,
  planDescriptionFromMessage,
  planTitleFromMessage,
  roomAttachmentsToAttachmentData,
  sendComposerAttachmentsOnce,
  type ComposerPlanReservation,
  uploadComposerFiles,
} from '@/lib/chat-attachments'

import { DockWorkspace } from '@/components/workbench/DockWorkspace'
import { SessionDockSurface } from '@/components/workbench/SessionDockSurface'
import {
  ScheduleMessageButton,
  ScheduleStrip,
} from '@/components/workbench/ScheduleMessageControl'

import {
  WorkspaceFileTree,
  type WorkspaceTreeCreateDraft,
} from '@/components/workbench/WorkspaceFileTree'
import { WorkspaceFileActions, type WorkspaceCreateKind } from '@/components/workbench/WorkspaceFileActions'
import { WorkspaceRecoveryPanel } from '@/components/workbench/WorkspaceRecoveryPanel'
import {
  WorkspaceEditorContent,
  WorkspaceEditorHeader,
} from '@/components/workbench/WorkspaceEditorPart'
import {
  WorkspaceDocumentDialogs,
  type WorkspaceDocumentDialogRequest,
} from '@/components/workbench/WorkspaceDocumentDialogs'
import {
  createWorkspaceEditorInput,
  workspaceAuthorityKey as createWorkspaceAuthorityKey,
  type WorkspaceEditorInput,
  type WorkspaceEditorResource,
} from '@/lib/project-workspace-editor-state'
import {
  ProjectWorkspaceDocumentController,
  type WorkspaceDocumentBuffer,
} from '@/lib/project-workspace-document-controller'
import { useProjectWorkspaceDirtyGuard } from '@/hooks/use-project-workspace-documents'
import { useProjectWorkspaceTree } from '@/hooks/use-project-workspace-tree'
import {
  DropdownMenu,
  DropdownMenuCheckboxItem,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import {
  createProjectWorkspaceDirectory,
  createProjectWorkspaceFile,
  getProjectWorkspaceCapabilities,
  getProjectWorkspaceChanges,
  getProjectWorkspaceFile,
  getProjectWorkspaceTree,
  importProjectWorkspaceFile,
  saveProjectWorkspaceFile,
  type WorkspaceMutationCapabilities,
} from '@/lib/workspace-api'
import { PdoApiError } from '@/lib/pdo-api'
import { listAgentDefinitions } from '@/lib/agent-definitions-api'
import { getRoomInvocationOptions, roomInvocationOptionsQueryKey } from '@/lib/room-agents-api'
import { fileMatchesReference, matchesResultSource, reduceResultAttention, sameResultOrigin, terminalResult,
  toolErrorMessages, workbenchResultKey, type WorkbenchResultEvent } from '@/lib/workbench-result-state'
import { AdjacentWorkPane } from '@/components/workbench/AdjacentWorkPane'
import { ToolResultCard } from '@/components/workbench/ToolResultCard'
import { ProjectWorkspaceImportQueue } from '@/lib/project-workspace-import-queue'

import { PdoContextSidebar } from '@/components/layout/PdoContextSidebar'
import { ThreadToolsMenu } from '@/components/layout/PdoContextHeader'
import { ComputerSetupPanel } from '@/components/workbench/ComputerSetupPanel'
import { threadAiSettingsSection } from '@/lib/admin-ai-routes'
import { getWorkbenchView, createWorkbenchViewActions, subscribeWorkbenchScope } from '@/stores/workbench-view-store'
import { workbenchViewKey, type ThreadCanvas, type WorkbenchScope, type WorkDestination, type WorkbenchView } from '@/lib/workbench-view-state'
import { isOneShotCommand, ordinarySubmitAvailable, submissionStatusLabel } from '@/lib/chat-submission-state'
import { getSubmissionForRevision } from '@/stores/chat-submission-store'
import { AppShell } from '@/components/layout/AppShell'
import { useAuth } from '@/components/auth/AuthProvider'
import { SessionScopeProvider, useSessionScope } from '@/contexts/session-scope'
import { ProjectInitializationGate } from '@/components/projects/ProjectInitializationGate'
import { AgentJoinMenu, canManageAgentsInChat } from '@/components/workbench/AgentJoinMenu'
import { RoomAgentAvatarStrip } from '@/components/workbench/RoomAgentAvatarStrip'
import { LiveVoiceController } from '@/components/workbench/voice/LiveVoiceController'
import { SessionChatTitle } from '@/components/workbench/SessionChatTitle'
import { ChatHistoryPanel } from '@/components/workbench/ChatHistoryPanel'
import { GroupThreadsDivider } from '@/components/workbench/GroupThreadsDivider'
import { ThreadParticipants } from '@/components/workbench/ThreadParticipants'
import { GroupChatControls } from '@/components/workbench/GroupChatControls'
import { GroupAvatar, GroupByline, GroupDelivery } from '@/components/workbench/GroupByline'
import type { GroupChat, GroupParticipant } from '@/lib/group-chat'
import { THREAD_WORK_DOCK_ID, ThreadWorkCanvas, ThreadWorkDock, ThreadWorkDockDivider, workDockMarkdown } from '@/components/workbench/ThreadWorkDock'
import { ThreadWorkFiles } from '@/components/workbench/ThreadWorkFiles'
import { PROJECT_THREADS_PARAM } from '@/lib/project-context-navigation'
import { getConversation } from '@/lib/home-start-api'
import {
  MAX_OPEN_SESSION_CHATS,
  SessionChatTabs,
  type SessionChatTab,
} from '@/components/workbench/SessionChatTabs'
import {
} from '@/components/workbench/rail-spec-icons'
import {
  APP_ROUTES,
  organizationProjectsRoute,
  projectProjectFilesRoute,
  projectRecentRoute,
  projectSessionChatRoute,
  projectSessionActivityRoute,
  projectSessionRoute,
} from '@/lib/app-routes'
import { defaultRouteForAuthScope } from '@/lib/auth-redirects'
import {
  canonicalOrganizationPublicId,
} from '@/lib/route-segments'
import {
  parseSessionScopeFromParams,
  storeSessionScope,
  type ClientSessionScope,
} from '@/lib/session-scope'
import {
  createSessionFeatureScope,
  dockSlugForTab,
  dockTabForFeature,
  isDockFeature,
  parseSessionActivity,
  scopedDockWindowName,
  type DockFeatureSlug,
  type DockTabId,
} from '@/lib/session-activity-route'
import { Sheet } from '@/components/layout/Sheet'
import { Sheet as Drawer, SheetContent as DrawerContent, SheetTitle as DrawerTitle } from '@/components/ui/sheet'
import { type PdoRoomMessage, usePdoRoom } from '@/hooks/use-pdo-room'
import { QUERY_KEYS, type ProjectWorkspaceWatchCursor } from '@/lib/query-policy'
import {
} from '@/lib/agent-customizations-route'
import {
} from '@/lib/project-agents-route'
import { bumpChatDraftRevision, getChatReplyTarget, getDraftSnapshot, useChatDraft, type ChatDraftScope } from '@/stores/chat-draft-store'
import { THREAD_DOCK_DIVIDER_PX, THREAD_DOCK_MAX_PERCENT, threadDockDragState, threadDockGeometry, threadDockLink, threadListBounds, type ThreadDockDragState } from '@/lib/thread-work-dock'
import { useCreateChatSession } from '@/hooks/use-create-chat-session'
import {
  createProjectSessionChat,
  firstOpenProjectSessionChat,
  listProjectSessionChats,
  projectSessionChatsQueryKey,
  reorderProjectSessionChats,
  type ProjectSessionChat,
  type ProjectSessionChats,
  updateProjectSessionChat,
} from '@/lib/session-chats-api'
import { setUserActiveContext, type UserAccount } from '@/lib/user-api'


import { useIsMobile } from '@/hooks/use-mobile'
import { useMonacoTheme } from '@/hooks/use-monaco-theme'
import { cn } from '@/lib/cn'
import { fontSlotCatalog, typographyStyle } from '@/lib/design-system'
import { ensureFontFacePackagesLoaded } from '@/lib/font-face-loader'
import { getVoiceStatus, transcribeVoiceSample } from '@/lib/voice-api'
import { notify } from '@/lib/notify'
import { Button } from '@/components/ui/button'
import {
  ResizablePanel,
  ResizablePanelGroup,
} from '@/components/ui/resizable'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { IconTooltip } from '@/components/ui/icon-tooltip'
import {
  Tooltip,
  TooltipContent,
  TooltipProvider,
  TooltipTrigger,
} from '@/components/ui/tooltip'

type WorkbenchMessage = {
  id?: number | string
  role: 'assistant' | 'user'
  sender?: string
  text: string
  reasoning?: string
  sources?: Array<{ title: string; href: string }>
  tool?: {
    name: string
    input: Record<string, unknown>
    output: Record<string, unknown>
  }
  /** AI Elements attachment display data (from room message attachments). */
  attachmentData?: AttachmentData[]
  isPlan?: boolean
  planTitle?: string
  planDescription?: string
  raw?: PdoRoomMessage
}

const CHAT_CHANNEL = 'general'
const DOCK_EDITOR_FONT_SIZE = 11

const defaultExpandedDockPaths = new Set([
  'src',
  'src/app',
  'src/app/(frontend)',
  'src/components',
  'src/components/ai-elements',
  'src/components/ui',
])

const defaultExpandedDocsPaths = new Set([
  'apps',
  'apps/internal',
  'apps/internal/content',
  'apps/internal/content/jwc-features',
  'apps/internal/content/projects',
  'apps/internal/content/projects/pdo',
  'apps/internal/content/projects/pdo/contracts',
  'apps/internal/content/storage-repos',
  'apps/internal/content/storage-repos/implementation-tracker',
])

const defaultExpandedChangesPaths = new Set([
  'changes:pdo',
  'changes:apps',
  'changes:apps/web',
  'changes:apps/web/src',
  'changes:apps/web/src/routes',
  'changes:apps/web/src/components',
  'changes:apps/web/src/components/ai-elements',
  'changes:apps/web/src/components/workbench',
  'changes:apps/devdocs',
  'changes:apps/devdocs/content',
  'changes:apps/devdocs/content/implementation',
  'changes:apps/devdocs/content/implementation/frontend',
  'changes:docs',
  'changes:docs/images',
])

type AuxiliaryTabId = 'changes' | 'files'
type OpenWorkspaceResource = WorkspaceEditorResource

const CHANGES_FILES_LIST_MIN_WIDTH = 180
const CHANGES_FILES_EDITOR_MIN_WIDTH = 300
const CHANGES_FILES_OPEN_MIN_WIDTH =
  CHANGES_FILES_LIST_MIN_WIDTH + CHANGES_FILES_EDITOR_MIN_WIDTH + 3
const CHANGES_FILES_LIST_DEFAULT_WIDTH = 220
type WorkbenchIcon = ComponentType<{
  size?: number | string
  stroke?: number
  className?: string
}>

/** Right-dock category tabs — dense, left-aligned workbench navigation. */
const auxiliaryTabs: Array<{ id: AuxiliaryTabId; label: string }> = [
  { id: 'changes', label: 'Changes' },
  { id: 'files', label: 'Files' },
]

/**
 * Shared chrome tabs (chat Conversation|History + dock Browser|… + Changes|Files).
 * Base UI uses `data-active` (not Radix `data-state=active`).
 * Active tab = solid muted fill, equal padding on every trigger (no flex-1 stretch).
 */
const chromeTabListClassName = cn(
  'h-7 w-fit min-w-0 shrink-0 items-center justify-start gap-0.5 rounded-none bg-transparent p-0',
  'text-muted-foreground shadow-none',
)

const chromeTabTriggerClassName = cn(
  'inline-flex h-auto min-h-0 flex-none shrink-0 grow-0 items-center justify-center gap-0',
  // ~5px padding all around (selected fill hugs the label tightly)
  'rounded-md border border-transparent bg-transparent p-[5px]',
  'text-center text-[11px] font-medium leading-none whitespace-nowrap text-muted-foreground shadow-none after:hidden',
  'hover:text-foreground',
  // Base UI active: solid fill, same box padding as inactive (no empty border look)
  'data-active:border-transparent data-active:bg-muted data-active:text-foreground data-active:shadow-none',
  'dark:data-active:border-transparent dark:data-active:bg-muted dark:data-active:text-foreground',
)

const COMPOSER_INPUT_FONT_FACE_ID = 'open-sans'
const composerInputFontStack = fontSlotCatalog()
  .find((entry) => entry.slot === 'ui')
  ?.options.find((option) => option.value === COMPOSER_INPUT_FONT_FACE_ID)
  ?.stack
const composerInputTypographyStyle = {
  ...typographyStyle('ui.md'),
  ...(composerInputFontStack ? { fontFamily: composerInputFontStack } : {}),
}

/**
 * Phosphor-only workbench glyphs. Bold for dense (12–14) and chrome (18).
 * fill = currentColor so muted/foreground tokens apply.
 */
function PhosphorIcon({
  className,
  path,
  size = 18,
}: {
  className?: string
  path: string
  size?: 12 | 14 | 16 | 18
}) {
  return (
    <svg
      aria-hidden="true"
      className={cn(
        'shrink-0',
        size === 12 && 'size-3',
        size === 14 && 'size-3.5',
        size === 16 && 'size-4',
        size === 18 && 'size-[18px]',
        className,
      )}
      fill="currentColor"
      focusable="false"
      height={size}
      viewBox="0 0 256 256"
      width={size}
      xmlns="http://www.w3.org/2000/svg"
    >
      <path d={path} />
    </svg>
  )
}

/** Phosphor Bold DotsThree — chat column header far-right control. */
function ChatHeaderMenuIcon() {
  return (
    <PhosphorIcon
      path="M140,128a12,12,0,1,1-12-12A12,12,0,0,1,140,128Zm56-12a12,12,0,1,0,12,12A12,12,0,0,0,196,116ZM60,116a12,12,0,1,0,12,12A12,12,0,0,0,60,116Z"
      size={18}
    />
  )
}

/** Phosphor Bold Sidebar — left/right Workbench column layout toggles. */
function WorkbenchPanelLayoutIcon({ side }: { side: 'left' | 'right' }) {
  return (
    <PhosphorIcon
      className={side === 'right' ? '-scale-x-100' : undefined}
      path="M216,36H40A20,20,0,0,0,20,56V200a20,20,0,0,0,20,20H216a20,20,0,0,0,20-20V56A20,20,0,0,0,216,36Zm-4,160H92V60H212Z"
      size={18}
    />
  )
}

/** Phosphor Bold ClockCounterClockwise. */
function PhosphorHistoryIcon({ className }: { className?: string }) {
  return (
    <PhosphorIcon
      className={className}
      path="M140,80v42.34l28.49,28.49a12,12,0,0,1-17,17l-32.68-32.69A12,12,0,0,1,116,126.34V80a12,12,0,0,1,24,0Zm-12-56A108.15,108.15,0,0,0,35.08,76.42L20.49,53.66a12,12,0,0,0-20.41,12.57L18.51,96.57A12,12,0,0,0,29,103.43H69.37a12,12,0,0,0,10.21-18.36,12,12,0,0,0-10.21-5.64H55.08A84,84,0,1,1,44,128a12,12,0,0,0-24,0A108,108,0,1,0,128,24Z"
      size={18}
    />
  )
}

/** Phosphor Bold Check. */
function PhosphorCheckIcon({ className, size = 18 }: { className?: string; size?: 12 | 14 | 16 | 18 }) {
  return (
    <PhosphorIcon
      className={className}
      path="M232.49,80.49l-128,128a12,12,0,0,1-17,0l-56-56a12,12,0,1,1,17-17L96,183,215.51,63.51a12,12,0,0,1,17,17Z"
      size={size}
    />
  )
}

/** Phosphor Bold X. */
function PhosphorXIcon({ className, size = 12 }: { className?: string; size?: 12 | 14 | 16 | 18 }) {
  return (
    <PhosphorIcon
      className={className}
      path="M208.49,191.51a12,12,0,0,1-17,17L128,145,64.49,208.49a12,12,0,0,1-17-17L111,128,47.51,64.49a12,12,0,0,1,17-17L128,111l63.51-63.52a12,12,0,0,1,17,17L145,128Z"
      size={size}
    />
  )
}

/** Phosphor Bold FileText. */
function PhosphorFileTextIcon({ className, size = 12 }: { className?: string; size?: 12 | 14 | 16 | 18 }) {
  return (
    <PhosphorIcon
      className={className}
      path="M216,84V216a20,20,0,0,1-20,20H60a20,20,0,0,1-20-20V40A20,20,0,0,1,60,20h96a12,12,0,0,1,8.49,3.51l56,56A12,12,0,0,1,216,84Zm-52-8h33.0L164,43Zm36,136V100H152a12,12,0,0,1-12-12V44H64V212H200Zm-36-56a12,12,0,0,0-12-12H96a12,12,0,0,0,0,24h56A12,12,0,0,0,164,156Zm0,40a12,12,0,0,0-12-12H96a12,12,0,0,0,0,24h56A12,12,0,0,0,164,196Z"
      size={size}
    />
  )
}

/** Phosphor Bold GitDiff. */
function PhosphorGitDiffIcon({ className, size = 14 }: { className?: string; size?: 12 | 14 | 16 | 18 }) {
  return (
    <PhosphorIcon
      className={className}
      path="M112,152a12,12,0,0,0-12,12v28.69L62.51,155A12,12,0,0,1,59,146.48V92.94a36,36,0,1,0-24,0v53.54a36,36,0,0,0,10.54,25.46L92.69,220H64a12,12,0,0,0,0,24h48a12,12,0,0,0,12-12V164A12,12,0,0,0,112,152ZM48,60A12,12,0,1,1,36,72,12,12,0,0,1,48,60Zm156,88V112.63a36,36,0,0,0-10.54-25.46L146.31,40H176a12,12,0,0,0,0-24H128a12,12,0,0,0-12,12V76a12,12,0,0,0,24,0V51.31L176.49,87.8A12,12,0,0,1,180,96.31V148a36,36,0,1,0,24,0Zm-12,48a12,12,0,1,1,12-12A12,12,0,0,1,192,196Z"
      size={size}
    />
  )
}

/** Phosphor Bold ListChecks. */
function PhosphorListChecksIcon({ className, size = 14 }: { className?: string; size?: 12 | 14 | 16 | 18 }) {
  return (
    <PhosphorIcon
      className={className}
      path="M228.49,76.49l-128,128a12,12,0,0,1-17,0l-56-56a12,12,0,0,1,17-17L92,179,211.51,59.51a12,12,0,0,1,17,17ZM40,108a12,12,0,0,0,8.49-3.51L68.49,84.49a12,12,0,0,0-17-17L28,91a12,12,0,0,0,12,17Zm0-48a12,12,0,0,0,8.49-3.51L84.49,20.49a12,12,0,0,0-17-17L28,43a12,12,0,0,0,12,17Z"
      size={size}
    />
  )
}

/** Phosphor Bold Globe — web search. */
function PhosphorGlobeIcon({ className, size = 18 }: { className?: string; size?: 12 | 14 | 16 | 18 }) {
  return (
    <PhosphorIcon
      className={className}
      path="M128,20A108,108,0,1,0,236,128,108.12,108.12,0,0,0,128,20Zm84,100H176.94a155.4,155.4,0,0,0-14.62-48.41A84.22,84.22,0,0,1,212,120ZM128,204a130.66,130.66,0,0,1-20.52-60h41A130.66,130.66,0,0,1,128,204ZM107.48,120A130.66,130.66,0,0,1,128,60a130.66,130.66,0,0,1,20.52,60Zm13.82-64.41A155.4,155.4,0,0,0,93.06,120H44A84.22,84.22,0,0,1,121.3,55.59ZM44,144H93.06a155.4,155.4,0,0,0,14.62,48.41A84.22,84.22,0,0,1,44,144Zm104.32,48.41A155.4,155.4,0,0,0,162.94,144H212A84.22,84.22,0,0,1,148.32,192.41Z"
      size={size}
    />
  )
}

function openChatTabs(
  catalog: ProjectSessionChat[] | undefined,
): SessionChatTab[] {
  if (!catalog) return []

  const available = catalog
    .filter((chat) => !chat.archivedAt && chat.isOpen)
    .sort((left, right) => left.position - right.position)
  if (available.length > MAX_OPEN_SESSION_CHATS) {
    throw new Error('The session has more than four open chats. Close a chat before opening another.')
  }
  return available.map((chat) => ({
    chatHash: chat.chatHash,
    hasUnread: chat.hasUnread,
    isMain: chat.isMain,
    title: chat.title,
  }))
}

type PdoRoomConnection = ReturnType<typeof usePdoRoom>
type CapturedComposerAttempt = {
  scope: WorkbenchScope; draftScope: ChatDraftScope; snapshot: ReturnType<typeof getDraftSnapshot>
  connection: PdoRoomConnection | null; lifetime: ReturnType<PdoRoomConnection['captureLegacyAction']>
  action: 'ordinary' | 'command' | 'attachment'; planChatHash: string | null; replyTo: number | null
}

function SessionChatRoomConnection({
  accountId,
  active,
  chatHash,
  onConnectionChange,
  repositoryAttachmentPublicId,
  repositoryPublicId,
  scope,
}: {
  accountId?: string
  active: boolean
  chatHash: string
  onConnectionChange: (chatHash: string, connection: PdoRoomConnection | null) => void
  repositoryAttachmentPublicId?: string
  repositoryPublicId?: string
  scope: ClientSessionScope
}) {
  const connection = usePdoRoom({
    accountId,
    channel: CHAT_CHANNEL,
    chatHash,
    organizationPublicId: scope.organizationPublicId,
    projectPublicId: scope.projectPublicId,
    repositoryAttachmentPublicId,
    repositoryPublicId,
    sessionHash: scope.sessionHash,
    workspaceEventCarrier: active
      && Boolean(repositoryAttachmentPublicId && repositoryPublicId),
  })
  useEffect(() => {
    onConnectionChange(chatHash, connection)
  }, [
    chatHash,
    connection.applySchedule,
    connection.inspectionOwnerKey,
    connection.inspections,
    connection.requestFileInspection,
    connection.retryFileInspection,
    connection.cancelFileInspection,
    connection.checkFileInspections,
    connection.closeReason,
    connection.connectionState,
    connection.groupChat,
    connection.messages,
    connection.reconnect,
    connection.schedules,
    connection.sendMessage,
    connection.captureLegacyAction,
    connection.checkOrdinarySubmission,
    connection.retryOrdinarySubmission,
    connection.sendLegacyActionOnce,
    connection.submissionCapability,
    connection.submissionStates,
    connection.submitOrdinaryMessage,
    onConnectionChange,
  ])
  useEffect(() => () => {
    onConnectionChange(chatHash, null)
  }, [chatHash, onConnectionChange])
  return null
}

/** Phosphor Bold MagnifyingGlass — 18px chrome search control. */
function PhosphorSearchIcon({ className }: { className?: string }) {
  return (
    <PhosphorIcon
      className={className}
      path="M232.49,215.51,185,168a92.12,92.12,0,1,0-17,17l47.53,47.54a12,12,0,0,0,17-17ZM44,112a68,68,0,1,1,68,68A68.07,68.07,0,0,1,44,112Z"
      size={18}
    />
  )
}

function ChangesTabIcon() {
  return (
    <PhosphorIcon
      path="M112,152a12,12,0,0,0-12,12v28.69L62.51,155A12,12,0,0,1,59,146.48V92.94a36,36,0,1,0-24,0v53.54a36,36,0,0,0,10.54,25.46L92.69,220H64a12,12,0,0,0,0,24h48a12,12,0,0,0,12-12V164A12,12,0,0,0,112,152ZM48,60A12,12,0,1,1,36,72,12,12,0,0,1,48,60Zm156,88V112.63a36,36,0,0,0-10.54-25.46L146.31,40H176a12,12,0,0,0,0-24H128a12,12,0,0,0-12,12V76a12,12,0,0,0,24,0V51.31L176.49,87.8A12,12,0,0,1,180,96.31V148a36,36,0,1,0,24,0Zm-12,48a12,12,0,1,1,12-12A12,12,0,0,1,192,196Z"
      size={18}
    />
  )
}

function FilesTabIcon() {
  return (
    <PhosphorIcon
      path="M216,84V216a20,20,0,0,1-20,20H60a20,20,0,0,1-20-20V40A20,20,0,0,1,60,20h96a12,12,0,0,1,8.49,3.51l56,56A12,12,0,0,1,216,84Zm-52-8h33L164,43Zm36,136V100H152a12,12,0,0,1-12-12V44H64V212H200Zm-36-56a12,12,0,0,0-12-12H96a12,12,0,0,0,0,24h56A12,12,0,0,0,164,156Zm0,40a12,12,0,0,0-12-12H96a12,12,0,0,0,0,24h56A12,12,0,0,0,164,196Z"
      size={18}
    />
  )
}

/** Changes | Files — same compact transparent chrome as dock + chat tabs. */
function AuxiliaryTabStrip({
  onTabClick,
}: {
  onTabClick: (tab: AuxiliaryTabId) => void
}) {
  return (
    <TabsList
      aria-label="Changes and Files"
      className={cn(
        chromeTabListClassName,
        'max-w-full shrink-0 overflow-x-auto overflow-y-hidden',
      )}
      variant="default"
    >
      {auxiliaryTabs.map((tab) => (
        <IconTooltip key={tab.id} label={tab.label}>
          <TabsTrigger
            aria-label={tab.label}
            className={chromeTabTriggerClassName}
            onClick={() => onTabClick(tab.id)}
            value={tab.id}
          >
            {tab.id === 'changes' ? <ChangesTabIcon /> : <FilesTabIcon />}
          </TabsTrigger>
        </IconTooltip>
      ))}
    </TabsList>
  )
}

const codePaneSource = `export default function WorkbenchPage() {
  return (
    <Tabs value={activeDockTab} onValueChange={handleDockTabChange}>
      <WorkbenchChatPane />
      <WorkbenchDock />
    </Tabs>
  )
}`

const changesOriginalSource = `function SourceViewerPane({ selectedPath, filename, language, code }) {
  return (
    <ResizablePanelGroup direction="horizontal">
      <WorkbenchRepositoryTree selectedPath={selectedPath} />
      <CodeBlock code={code} language={language} />
    </ResizablePanelGroup>
  )
}`

const changesModifiedSource = `function SourceViewerPane({ selectedPath, filename, language, code }) {
  return (
    <DockWorkspace
      title={filename}
      path={selectedPath}
      showSidebarLabel={false}
      sidebarDefaultSize="30%"
      sidebar={<WorkbenchRepositoryTree selectedPath={selectedPath} />}
      main={<MonacoEditor path={selectedPath} value={code} />}
    />
  )
}`

type WorkbenchChangeItem = {
  path: string
  name: string
  additions: number
  deletions: number
  status: 'added' | 'modified' | 'deleted'
  language: 'typescript' | 'markdown' | 'plaintext'
  original: string
  modified: string
}

const workbenchChangeItems: WorkbenchChangeItem[] = [
  {
    path: 'apps/web/src/routes/workbench.tsx',
    name: 'workbench.tsx',
    additions: 128,
    deletions: 36,
    status: 'modified',
    language: 'typescript',
    original: changesOriginalSource,
    modified: changesModifiedSource,
  },
  {
    path: 'apps/web/src/components/ai-elements/file-tree.tsx',
    name: 'file-tree.tsx',
    additions: 51,
    deletions: 14,
    status: 'modified',
    language: 'typescript',
    original: `export const FileTreeFile = ({ path, name }) => {
  return (
    <div className="flex h-[22px] items-center gap-1.5 rounded-[3px] px-1">
      <IconFile className="size-3.5" />
      <FileTreeName>{name}</FileTreeName>
    </div>
  )
}`,
    modified: `export const FileTreeFile = ({
  path,
  name,
  status,
  additions,
  deletions,
}) => {
  return (
    <div className="flex h-5 items-center gap-1 rounded-none px-1.5">
      <IconFile className="size-3" />
      <FileTreeName className={status === 'deleted' ? 'line-through' : undefined}>
        {name}
      </FileTreeName>
      <FileTreeStats additions={additions} deletions={deletions} status={status} />
    </div>
  )
}`,
  },
  {
    path: 'apps/web/src/components/workbench/DockWorkspace.tsx',
    name: 'DockWorkspace.tsx',
    additions: 18,
    deletions: 6,
    status: 'modified',
    language: 'typescript',
    original: `function DockWorkspace({ title, sidebarLabel = 'Files', sidebar, main }) {
  return (
    <ResizablePanel defaultSize="32%" minSize="22%">
      <div className="h-7 px-2 uppercase">{sidebarLabel}</div>
      {sidebar}
    </ResizablePanel>
  )
}`,
    modified: `function DockWorkspace({
  title,
  sidebar,
  main,
  sidebarDefaultSize = '32%',
  sidebarMinSize = '22%',
  showSidebarLabel = true,
}) {
  return (
    <ResizablePanel defaultSize={sidebarDefaultSize} minSize={sidebarMinSize}>
      {showSidebarLabel ? <div className="h-7 px-2 uppercase">Files</div> : null}
      {sidebar}
    </ResizablePanel>
  )
}`,
  },
  {
    path: 'apps/devdocs/content/implementation/frontend/closure-conformance-workflow.mdx',
    name: 'closure-conformance-workflow.mdx',
    additions: 0,
    deletions: 18,
    status: 'deleted',
    language: 'markdown',
    original: `# Closure Conformance Workflow

This page belonged to the previous devdocs scaffold and is shown here as a
deleted workbench artifact in the current working-tree preview.`,
    modified: '',
  },
  {
    path: 'docs/images/current-ours.png',
    name: 'current-ours.png',
    additions: 16,
    deletions: 0,
    status: 'added',
    language: 'plaintext',
    original: '',
    modified: `Binary visual checkpoint added for comparison.

The Changes pane shows image artifacts in the changed-file navigator and keeps
the main editor area focused on text diffs when a source file is selected.`,
  },
]

const workbenchChangeTotals = workbenchChangeItems.reduce(
  (totals, change) => ({
    additions: totals.additions + change.additions,
    deletions: totals.deletions + change.deletions,
  }),
  { additions: 0, deletions: 0 }
)

const docsPaneSource = `# Workbench Surface

- Chat composer uses AI Elements PromptInput.
- Right dock tabs are shadcn Tabs in the shell header.
- Docs tab owns the secondary docs file tree, not the primary app sidebar.
- Code and document panes reserve the Monaco and Tiptap slots.
- Terminal renders the read-only agent snapshot stream from /api/terminal.`

const dockContentClassName =
  'm-0 flex h-full min-h-0 flex-1 overflow-hidden'
const dockWorkspaceContentClassName = `${dockContentClassName} w-full max-w-full bg-transparent`

function pxToResizablePercent(px: number, groupWidthPx: number, fallbackPercent: number) {
  if (groupWidthPx <= 0) {
    return fallbackPercent
  }

  return Math.min(100, Math.max(0, (px / groupWidthPx) * 100))
}

function ComposerAttachmentItem({
  attachment,
  onRemove,
}: {
  attachment: AttachmentData
  onRemove: (id: string) => void
}) {
  const handleRemove = useCallback(() => {
    onRemove(attachment.id)
  }, [attachment.id, onRemove])

  return (
    <Attachment data={attachment} onRemove={handleRemove}>
      <AttachmentPreview />
      <AttachmentRemove />
    </Attachment>
  )
}

function ComposerAttachmentsDisplay() {
  const attachments = usePromptInputAttachments()

  const handleRemove = useCallback(
    (id: string) => {
      attachments.remove(id)
    },
    [attachments]
  )

  if (attachments.files.length === 0) {
    return null
  }

  return (
    <Attachments variant="inline">
      {attachments.files.map((attachment) => (
        <ComposerAttachmentItem
          attachment={attachment}
          key={attachment.id}
          onRemove={handleRemove}
        />
      ))}
    </Attachments>
  )
}

function ComposerSendControls({ text, available, oneShotReady }: { text: string; available: boolean; oneShotReady: boolean }) {
  const attachments = usePromptInputAttachments()
  if (attachments.files.length > 0 || isOneShotCommand(text)) {
    const attachment = attachments.files.length > 0
    return <Button aria-label={attachment ? 'Send files once' : 'Run command once'} disabled={!oneShotReady}
      name="composer-action" value={attachment ? 'attachment' : 'command'} type="submit" size="sm"
      className="h-7 shrink-0 rounded-full px-2 text-xs" title="Send once; check the conversation before repeating.">
      {attachment ? 'Send files once' : 'Run once'}
    </Button>
  }
  return <PromptInputSubmit aria-label="Send message" disabled={!available}
    className="size-7 shrink-0 rounded-full border-0 bg-foreground/85 text-background shadow-none hover:bg-foreground hover:text-background">
    <PhosphorArrowUpIcon className="size-4" />
  </PromptInputSubmit>
}

/** Phosphor Regular icons for the chat composer toolbar (currentColor). */
/** Phosphor plus — composer add/context control. */
function PhosphorPlusIcon({ className }: { className?: string }) {
  return (
    <svg
      aria-hidden="true"
      className={className}
      fill="currentColor"
      height="16"
      viewBox="0 0 256 256"
      width="16"
      xmlns="http://www.w3.org/2000/svg"
    >
      <path d="M228,128a12,12,0,0,1-12,12H140v76a12,12,0,0,1-24,0V140H40a12,12,0,0,1,0-24h76V40a12,12,0,0,1,24,0v76h76A12,12,0,0,1,228,128Z" />
    </svg>
  )
}

function PhosphorArrowUpIcon({ className }: { className?: string }) {
  return (
    <svg
      aria-hidden="true"
      className={className}
      fill="currentColor"
      height="20"
      viewBox="0 0 256 256"
      width="20"
      xmlns="http://www.w3.org/2000/svg"
    >
      <path d="M208.49,120.49a12,12,0,0,1-17,0L140,69V216a12,12,0,0,1-24,0V69L64.49,120.49a12,12,0,0,1-17-17l72-72a12,12,0,0,1,17,0l72,72A12,12,0,0,1,208.49,120.49Z" />
    </svg>
  )
}

function PhosphorMicrophoneIcon({ className }: { className?: string }) {
  return (
    <svg
      aria-hidden="true"
      className={className}
      fill="currentColor"
      height="16"
      viewBox="0 0 256 256"
      width="16"
      xmlns="http://www.w3.org/2000/svg"
    >
      <path d="M128,180a52.06,52.06,0,0,0,52-52V64A52,52,0,0,0,76,64v64A52.06,52.06,0,0,0,128,180ZM100,64a28,28,0,0,1,56,0v64a28,28,0,0,1-56,0Zm40,155.22V240a12,12,0,0,1-24,0V219.22A92.14,92.14,0,0,1,36,128a12,12,0,0,1,24,0,68,68,0,0,0,136,0,12,12,0,0,1,24,0A92.14,92.14,0,0,1,140,219.22Z" />
    </svg>
  )
}

function WorkbenchRepositoryTree({ selectedPath }: { selectedPath: string }) {
  return (
    <FileTree
      className="h-full rounded-none border-0 bg-transparent"
      defaultExpanded={defaultExpandedDockPaths}
      selectedPath={selectedPath}
    >
      <FileTreeFolder name="src" path="src">
        <FileTreeFolder name="app" path="src/app">
          <FileTreeFolder name="(frontend)" path="src/app/(frontend)">
            <FileTreeFile
              name="workbench.tsx"
              path="apps/web/src/routes/workbench.tsx"
            />
            <FileTreeFile
              name="[[...slug]]/page.tsx"
              path="src/app/(frontend)/[[...slug]]/page.tsx"
            />
          </FileTreeFolder>
        </FileTreeFolder>
        <FileTreeFolder name="components" path="src/components">
          <FileTreeFolder name="ai-elements" path="src/components/ai-elements">
            <FileTreeFile name="file-tree.tsx" path="src/components/ai-elements/file-tree.tsx" />
            <FileTreeFile name="terminal.tsx" path="src/components/ai-elements/terminal.tsx" />
            <FileTreeFile name="web-preview.tsx" path="src/components/ai-elements/web-preview.tsx" />
            <FileTreeFile name="prompt-input.tsx" path="src/components/ai-elements/prompt-input.tsx" />
          </FileTreeFolder>
          <FileTreeFolder name="ui" path="src/components/ui">
            <FileTreeFile name="dialog.tsx" path="src/components/ui/dialog.tsx" />
            <FileTreeFile name="resizable.tsx" path="src/components/ui/resizable.tsx" />
            <FileTreeFile name="sidebar.tsx" path="src/components/ui/sidebar.tsx" />
            <FileTreeFile name="tabs.tsx" path="src/components/ui/tabs.tsx" />
          </FileTreeFolder>
        </FileTreeFolder>
      </FileTreeFolder>
      <FileTreeFolder name="apps" path="apps">
        <FileTreeFolder name="internal" path="apps/internal">
          <FileTreeFolder name="content" path="apps/internal/content">
            <FileTreeFile
              name="jwc-features/meta.json"
              path="apps/internal/content/jwc-features/meta.json"
            />
          </FileTreeFolder>
        </FileTreeFolder>
      </FileTreeFolder>
    </FileTree>
  )
}

function ChangeCounts({
  additions,
  deletions,
  className,
}: {
  additions: number
  deletions: number
  className?: string
}) {
  return (
    <div
      className={`ml-auto flex shrink-0 items-center gap-1.5 ${className ?? ''}`}
      style={typographyStyle('code.stat')}
    >
      {additions > 0 ? <span className="text-emerald-500">+{additions}</span> : null}
      {deletions > 0 ? <span className="text-rose-500">-{deletions}</span> : null}
    </div>
  )
}

function WorkbenchChangesTree({
  selectedPath,
  onSelect,
  showStats = true,
}: {
  selectedPath: string
  onSelect: (path: string) => void
  showStats?: boolean
}) {
  const handleSelect = useCallback(
    (path: string) => {
      if (workbenchChangeItems.some((change) => change.path === path)) {
        onSelect(path)
      }
    },
    [onSelect]
  )

  return (
    <div
      className="flex h-full min-h-0 min-w-0 flex-col overflow-hidden bg-background"
      data-testid="changes-tree"
    >
      <div className="flex h-8 shrink-0 items-center gap-1.5 border-b border-border/25 px-2" style={typographyStyle('ui.caption')}>
        <PhosphorGitDiffIcon className="shrink-0 text-muted-foreground" size={14} />
        <span className="min-w-0 truncate font-medium text-foreground">All changes</span>
        {showStats ? (
          <ChangeCounts
            additions={workbenchChangeTotals.additions}
            deletions={workbenchChangeTotals.deletions}
          />
        ) : null}
      </div>

      <div className="min-h-0 min-w-0 flex-1 overflow-auto">
        <FileTree
          className="min-h-full max-w-full rounded-none border-0 bg-transparent"
          defaultExpanded={defaultExpandedChangesPaths}
          density="compact"
          onSelect={handleSelect}
          selectedPath={selectedPath}
          showGuides={false}
          showStats={showStats}
        >
          <FileTreeFolder
            additions={workbenchChangeTotals.additions}
            deletions={workbenchChangeTotals.deletions}
            name="pdo"
            path="changes:pdo"
          >
            <FileTreeFolder additions={197} deletions={74} name="apps" path="changes:apps">
              <FileTreeFolder additions={197} deletions={56} name="web" path="changes:apps/web">
                <FileTreeFolder additions={197} deletions={56} name="src" path="changes:apps/web/src">
                  <FileTreeFolder
                    additions={128}
                    deletions={36}
                    name="routes"
                    path="changes:apps/web/src/routes"
                  >
                    <FileTreeFile
                      additions={128}
                      deletions={36}
                      name="workbench.tsx"
                      path="apps/web/src/routes/workbench.tsx"
                      status="modified"
                    />
                  </FileTreeFolder>
                  <FileTreeFolder
                    additions={69}
                    deletions={20}
                    name="components"
                    path="changes:apps/web/src/components"
                  >
                    <FileTreeFolder
                      additions={51}
                      deletions={14}
                      name="ai-elements"
                      path="changes:apps/web/src/components/ai-elements"
                    >
                      <FileTreeFile
                        additions={51}
                        deletions={14}
                        name="file-tree.tsx"
                        path="apps/web/src/components/ai-elements/file-tree.tsx"
                        status="modified"
                      />
                    </FileTreeFolder>
                    <FileTreeFolder
                      additions={18}
                      deletions={6}
                      name="workbench"
                      path="changes:apps/web/src/components/workbench"
                    >
                      <FileTreeFile
                        additions={18}
                        deletions={6}
                        name="DockWorkspace.tsx"
                        path="apps/web/src/components/workbench/DockWorkspace.tsx"
                        status="modified"
                      />
                    </FileTreeFolder>
                  </FileTreeFolder>
                </FileTreeFolder>
              </FileTreeFolder>
              <FileTreeFolder additions={0} deletions={18} name="devdocs" path="changes:apps/devdocs">
                <FileTreeFolder
                  additions={0}
                  deletions={18}
                  name="content"
                  path="changes:apps/devdocs/content"
                >
                  <FileTreeFolder
                    additions={0}
                    deletions={18}
                    name="implementation"
                    path="changes:apps/devdocs/content/implementation"
                  >
                    <FileTreeFolder
                      additions={0}
                      deletions={18}
                      name="frontend"
                      path="changes:apps/devdocs/content/implementation/frontend"
                    >
                      <FileTreeFile
                        deletions={18}
                        icon={<PhosphorFileTextIcon className="text-muted-foreground" size={12} />}
                        name="closure-conformance-workflow.mdx"
                        path="apps/devdocs/content/implementation/frontend/closure-conformance-workflow.mdx"
                        status="deleted"
                      />
                    </FileTreeFolder>
                  </FileTreeFolder>
                </FileTreeFolder>
              </FileTreeFolder>
            </FileTreeFolder>
            <FileTreeFolder additions={16} deletions={0} name="docs" path="changes:docs">
              <FileTreeFolder additions={16} deletions={0} name="images" path="changes:docs/images">
                <FileTreeFile
                  additions={16}
                  name="current-ours.png"
                  path="docs/images/current-ours.png"
                  status="added"
                />
              </FileTreeFolder>
            </FileTreeFolder>
          </FileTreeFolder>
        </FileTree>
      </div>
    </div>
  )
}

function WorkbenchDocsTree({ selectedPath }: { selectedPath: string }) {
  return (
    <FileTree
      className="h-full rounded-none border-0 bg-transparent"
      defaultExpanded={defaultExpandedDocsPaths}
      selectedPath={selectedPath}
    >
      <FileTreeFolder name="apps" path="apps">
        <FileTreeFolder name="internal" path="apps/internal">
          <FileTreeFolder name="content" path="apps/internal/content">
            <FileTreeFolder name="jwc-features" path="apps/internal/content/jwc-features">
              <FileTreeFile
                name="index.mdx"
                path="apps/internal/content/jwc-features/index.mdx"
              />
              <FileTreeFile
                name="meta.json"
                path="apps/internal/content/jwc-features/meta.json"
              />
              <FileTreeFolder
                name="implementation-tracker"
                path="apps/internal/content/jwc-features/implementation-tracker"
              >
                <FileTreeFile
                  name="index.mdx"
                  path="apps/internal/content/jwc-features/implementation-tracker/index.mdx"
                />
              </FileTreeFolder>
            </FileTreeFolder>
            <FileTreeFolder name="projects" path="apps/internal/content/projects">
              <FileTreeFolder name="pdo" path="apps/internal/content/projects/pdo">
                <FileTreeFile
                  name="index.mdx"
                  path="apps/internal/content/projects/pdo/index.mdx"
                />
                <FileTreeFile
                  name="governance.mdx"
                  path="apps/internal/content/projects/pdo/governance.mdx"
                />
                <FileTreeFolder
                  name="contracts"
                  path="apps/internal/content/projects/pdo/contracts"
                >
                  <FileTreeFile
                    name="frontend.mdx"
                    path="apps/internal/content/projects/pdo/contracts/frontend.mdx"
                  />
                  <FileTreeFile
                    name="backend.mdx"
                    path="apps/internal/content/projects/pdo/contracts/backend.mdx"
                  />
                  <FileTreeFile
                    name="architecture.mdx"
                    path="apps/internal/content/projects/pdo/contracts/architecture.mdx"
                  />
                </FileTreeFolder>
              </FileTreeFolder>
              <FileTreeFolder name="blockdata" path="apps/internal/content/projects/blockdata">
                <FileTreeFile
                  name="index.mdx"
                  path="apps/internal/content/projects/blockdata/index.mdx"
                />
                <FileTreeFolder
                  name="contracts"
                  path="apps/internal/content/projects/blockdata/contracts"
                >
                  <FileTreeFile
                    name="frontend.mdx"
                    path="apps/internal/content/projects/blockdata/contracts/frontend.mdx"
                  />
                  <FileTreeFile
                    name="backend.mdx"
                    path="apps/internal/content/projects/blockdata/contracts/backend.mdx"
                  />
                  <FileTreeFile
                    name="architecture.mdx"
                    path="apps/internal/content/projects/blockdata/contracts/architecture.mdx"
                  />
                </FileTreeFolder>
              </FileTreeFolder>
            </FileTreeFolder>
            <FileTreeFolder name="research" path="apps/internal/content/research">
              <FileTreeFile name="index.mdx" path="apps/internal/content/research/index.mdx" />
              <FileTreeFolder name="papers" path="apps/internal/content/research/papers">
                <FileTreeFile name="index.mdx" path="apps/internal/content/research/papers/index.mdx" />
              </FileTreeFolder>
            </FileTreeFolder>
            <FileTreeFolder name="storage-repos" path="apps/internal/content/storage-repos">
              <FileTreeFolder
                name="implementation-tracker"
                path="apps/internal/content/storage-repos/implementation-tracker"
              >
                <FileTreeFile
                  name="progress.mdx"
                  path="apps/internal/content/storage-repos/implementation-tracker/progress.mdx"
                />
                <FileTreeFolder
                  name="497e8bc7-workbench-migration"
                  path="apps/internal/content/storage-repos/implementation-tracker/497e8bc7-workbench-migration"
                >
                  <FileTreeFile
                    name="plan-r2.mdx"
                    path="apps/internal/content/storage-repos/implementation-tracker/497e8bc7-workbench-migration/plan-r2.mdx"
                  />
                  <FileTreeFile
                    name="evidence-r1.mdx"
                    path="apps/internal/content/storage-repos/implementation-tracker/497e8bc7-workbench-migration/evidence-r1.mdx"
                  />
                </FileTreeFolder>
              </FileTreeFolder>
            </FileTreeFolder>
          </FileTreeFolder>
        </FileTreeFolder>
      </FileTreeFolder>
    </FileTree>
  )
}

function SourceViewerPane({
  selectedPath,
  title,
  language,
  code,
  icon,
}: {
  selectedPath: string
  title: string
  language: 'tsx' | 'markdown'
  code: string
  icon: WorkbenchIcon
}) {
  const monacoTheme = useMonacoTheme()
  const [treeSelected, setTreeSelected] = useState(selectedPath)

  return (
    <DockWorkspace
      title={title}
      path={selectedPath}
      icon={icon}
      sidebar={
        <WorkbenchChangesTree
          onSelect={setTreeSelected}
          selectedPath={treeSelected}
          showStats={false}
        />
      }
      main={
        <Editor
          defaultLanguage={language === 'tsx' ? 'typescript' : 'markdown'}
          theme={monacoTheme}
          options={{
            fontSize: DOCK_EDITOR_FONT_SIZE,
            lineDecorationsWidth: 12,
            lineNumbersMinChars: 3,
            minimap: { enabled: false },
            padding: { top: 12 },
            readOnly: true,
            scrollBeyondLastLine: false,
            wordWrap: 'on',
          }}
          path={selectedPath}
          value={code}
        />
      }
    />
  )
}

function ChangesViewerPane({
  onOpenResource,
  scope,
  selectedPath,
}: {
  onOpenResource: (resource: OpenWorkspaceResource) => void
  scope: ClientSessionScope
  selectedPath: string
}) {
  const changesQuery = useQuery({
    queryKey: QUERY_KEYS.projectWorkspace.changes(scope),
    queryFn: () => getProjectWorkspaceChanges(scope),
    refetchOnWindowFocus: false,
  })
  const changes = changesQuery.data?.changes ?? []
  const changeTotals = useMemo(() => changes.reduce(
    (totals, change) => ({
      additions: totals.additions + change.additions,
      deletions: totals.deletions + change.deletions,
    }),
    { additions: 0, deletions: 0 },
  ), [changes])
  const handleSelectChange = useCallback((path: string) => {
    const data = changesQuery.data
    onOpenResource({
      kind: 'changes',
      path,
      repositoryAttachmentPublicId: data?.repository_attachment_public_id,
      repositoryPublicId: data?.repository_public_id,
    })
  }, [changesQuery.data, onOpenResource])

  return (
    <div className="flex h-full min-h-0 flex-col">
      <WorkspaceFileTree
        className="box-border min-h-0 flex-1 px-2 py-1"
        emptyText={
          changesQuery.isError
            ? changesQuery.error instanceof Error
              ? `${changesQuery.error.message} — restart the API if /api/workspace routes are new.`
              : 'Changes unavailable.'
            : changesQuery.isLoading
              ? 'Loading changes...'
              : 'No changes in the working tree.'
        }
        entries={changes}
        onSelect={handleSelectChange}
        rootName={changesQuery.data?.root ?? 'changes'}
        selectedPath={selectedPath}
      />
      <div
        className="flex h-8 shrink-0 items-center border-t border-border/25 px-2 text-xs"
        data-testid="workspace-changes-summary"
      >
        <span className="font-medium">All changes</span>
        <span className="ml-auto flex gap-1 tabular-nums">
          <span className="text-emerald-500">+{changeTotals.additions}</span>
          <span className="text-rose-500">-{changeTotals.deletions}</span>
        </span>
      </div>
    </div>
  )
}

function FilesViewerPane({
  active,
  capabilities,
  onOpenResource,
  onSelectTarget,
  scope,
  selectedPath,
  selectedTarget,
}: {
  active: boolean
  capabilities?: WorkspaceMutationCapabilities
  onOpenResource: (resource: OpenWorkspaceResource) => void
  onSelectTarget: (path: string) => void
  scope: ClientSessionScope
  selectedPath: string
  selectedTarget: string
}) {
  const queryClient = useQueryClient()
  const [actionError, setActionError] = useState<string | null>(null)
  const [createDraft, setCreateDraft] = useState<{
    kind: WorkspaceCreateKind
    name: string
    parent: string
    submitting: boolean
  } | null>(null)
  const treeQuery = useProjectWorkspaceTree(scope, active, capabilities)
  const watchCursorQuery = useQuery<ProjectWorkspaceWatchCursor | null>({
    enabled: false,
    queryFn: async () => null,
    queryKey: QUERY_KEYS.projectWorkspace.watchCursor(scope),
  })
  const files = treeQuery.data?.files ?? []
  const directories = treeQuery.data?.directories ?? []
  const authorityMatches = !capabilities || !treeQuery.data || (
    capabilities.repository_public_id === treeQuery.data.repository_public_id
    && capabilities.repository_attachment_public_id
      === treeQuery.data.repository_attachment_public_id
  )
  const mutationsAvailable = Boolean(
    capabilities?.mutation.state === 'available' && authorityMatches,
  )
  const maxImportBytes = capabilities?.mutation.max_import_bytes ?? 50 * 1024 * 1024
  const maxImportFiles = capabilities?.mutation.max_import_files ?? 100
  const importQueue = useMemo(
    () => new ProjectWorkspaceImportQueue(maxImportBytes, maxImportFiles),
    [maxImportBytes, maxImportFiles],
  )
  const importSnapshot = useSyncExternalStore(
    importQueue.subscribe,
    importQueue.getSnapshot,
    importQueue.getSnapshot,
  )
  const importTargetRef = useRef(selectedTarget)
  const importAuthorityKey = capabilities
    ? `${capabilities.repository_public_id}\u0000${capabilities.repository_attachment_public_id}`
    : null

  useEffect(() => () => importQueue.reset(), [importQueue])
  useEffect(() => {
    importQueue.reset()
    importTargetRef.current = selectedTarget
    setCreateDraft(null)
  }, [importAuthorityKey, importQueue])

  const invalidateWorkspaceLists = useCallback(async () => {
    await Promise.all([
      queryClient.invalidateQueries({ queryKey: QUERY_KEYS.projectWorkspace.tree(scope) }),
      queryClient.invalidateQueries({ queryKey: QUERY_KEYS.projectWorkspace.changes(scope) }),
    ])
  }, [queryClient, scope])

  const refreshWorkspace = useCallback(async () => {
    const cursorKey = QUERY_KEYS.projectWorkspace.watchCursor(scope)
    const cursor = queryClient.getQueryData<ProjectWorkspaceWatchCursor>(cursorKey)
    if (
      cursor?.state === 'stale'
      && cursor.reason !== 'watch_unavailable'
      && cursor.reason !== 'connecting'
    ) {
      queryClient.setQueryData(cursorKey, {
        ...cursor,
        reason: undefined,
        state: 'reconciling',
      })
      return
    }
    await queryClient.invalidateQueries({
      queryKey: QUERY_KEYS.projectWorkspace.scope(scope),
      refetchType: 'all',
    })
  }, [queryClient, scope])

  const assertMutationAuthority = useCallback((result: {
    repository_public_id: string
    repository_attachment_public_id: string
  }) => {
    if (
      !capabilities
      || result.repository_public_id !== capabilities.repository_public_id
      || result.repository_attachment_public_id
        !== capabilities.repository_attachment_public_id
    ) throw new Error('The workspace response did not match the active repository attachment.')
  }, [capabilities])

  const handleCreate = useCallback(async (
    kind: WorkspaceCreateKind,
    name: string,
    parent: string,
  ) => {
    if (!mutationsAvailable || !capabilities) return
    setActionError(null)
    try {
      const result = kind === 'file'
        ? await createProjectWorkspaceFile(scope, {
            name,
            parent,
            repository_attachment_public_id: capabilities.repository_attachment_public_id,
            repository_public_id: capabilities.repository_public_id,
          })
        : await createProjectWorkspaceDirectory(scope, {
            name,
            parent,
            repository_attachment_public_id: capabilities.repository_attachment_public_id,
            repository_public_id: capabilities.repository_public_id,
          })
      assertMutationAuthority(result)
      await invalidateWorkspaceLists()
      if (kind === 'directory' && result.path) {
        onSelectTarget(result.path)
      } else if (kind === 'file' && result.path) {
        onOpenResource({
          kind: 'file',
          path: result.path,
          repositoryAttachmentPublicId: result.repository_attachment_public_id,
          repositoryPublicId: result.repository_public_id,
        })
      }
    } catch (error) {
      setActionError(error instanceof Error ? error.message : 'The item could not be created.')
      throw error
    }
  }, [
    assertMutationAuthority,
    capabilities,
    invalidateWorkspaceLists,
    mutationsAvailable,
    onOpenResource,
    onSelectTarget,
    scope,
  ])

  const beginCreate = useCallback((kind: WorkspaceCreateKind) => {
    if (!mutationsAvailable) return
    setActionError(null)
    setCreateDraft({ kind, name: '', parent: selectedTarget, submitting: false })
  }, [mutationsAvailable, selectedTarget])

  const submitCreate = useCallback(async (nameOverride?: string) => {
    if (!createDraft || createDraft.submitting) return
    const name = (nameOverride ?? createDraft.name).trim()
    if (!name) return
    const request = { ...createDraft, name }
    setCreateDraft({ ...request, submitting: true })
    try {
      await handleCreate(request.kind, request.name, request.parent)
      setCreateDraft(null)
    } catch {
      setCreateDraft((current) => current ? { ...current, submitting: false } : current)
    }
  }, [createDraft, handleCreate])

  const treeCreateDraft = useMemo<WorkspaceTreeCreateDraft | null>(() => (
    createDraft
      ? {
          ...createDraft,
          onCancel: () => setCreateDraft(null),
          onNameChange: (name) => setCreateDraft((current) => (
            current ? { ...current, name } : current
          )),
          onSubmit: submitCreate,
        }
      : null
  ), [createDraft, submitCreate])

  const importRunner = useCallback(async (file: File, signal: AbortSignal) => {
    if (!capabilities) throw new Error('Workspace mutation authority is unavailable.')
    const result = await importProjectWorkspaceFile(scope, {
      file,
      name: file.name,
      parent: importTargetRef.current,
      repository_attachment_public_id: capabilities.repository_attachment_public_id,
      repository_public_id: capabilities.repository_public_id,
      signal,
    })
    assertMutationAuthority(result)
    await invalidateWorkspaceLists()
  }, [assertMutationAuthority, capabilities, invalidateWorkspaceLists, scope])

  const addFiles = useCallback((selectedFiles: File[]) => {
    if (!mutationsAvailable) return
    setActionError(null)
    try {
      importTargetRef.current = selectedTarget
      importQueue.load(selectedFiles)
      void importQueue.run(importRunner)
    } catch (error) {
      setActionError(error instanceof Error ? error.message : 'The files could not be added.')
    }
  }, [importQueue, importRunner, mutationsAvailable, selectedTarget])

  const addDroppedFiles = useCallback((transfer: DataTransfer, target: string) => {
    const items = Array.from(transfer.items)
    if (!items.length || items.some((item) => item.kind !== 'file')) {
      setActionError('Only regular files can be added. Folder drops are not supported.')
      return
    }
    const files: File[] = []
    for (const item of items) {
      const entry = (item as DataTransferItem & {
        webkitGetAsEntry?: () => { isDirectory?: boolean } | null
      }).webkitGetAsEntry?.()
      if (entry?.isDirectory) {
        setActionError('Folder drops are not supported.')
        return
      }
      const file = item.getAsFile()
      if (!file || (file as File & { webkitRelativePath?: string }).webkitRelativePath) {
        setActionError('Only regular files can be added.')
        return
      }
      files.push(file)
    }
    onSelectTarget(target)
    importTargetRef.current = target
    try {
      importQueue.load(files)
      void importQueue.run(importRunner)
    } catch (error) {
      setActionError(error instanceof Error ? error.message : 'The files could not be added.')
    }
  }, [importQueue, importRunner, onSelectTarget])

  const handleRecoveryResolved = useCallback(async (result: {
    path?: string
    repository_attachment_public_id: string
    repository_public_id: string
  }) => {
    assertMutationAuthority(result)
    const invalidations = [
      queryClient.invalidateQueries({
        queryKey: QUERY_KEYS.projectWorkspace.capabilities(scope),
      }),
      queryClient.invalidateQueries({ queryKey: QUERY_KEYS.projectWorkspace.tree(scope) }),
      queryClient.invalidateQueries({ queryKey: QUERY_KEYS.projectWorkspace.changes(scope) }),
    ]
    if (result.path) {
      invalidations.push(queryClient.invalidateQueries({
        queryKey: QUERY_KEYS.projectWorkspace.file(scope, result.path),
      }))
    }
    await Promise.all(invalidations)
  }, [assertMutationAuthority, queryClient, scope])

  return (
    <div className="flex h-full min-h-0 w-full min-w-0 flex-col">
      <div className="flex shrink-0 items-center gap-2 border-b border-border/50 px-2 py-1 text-xs text-muted-foreground" data-testid="workspace-tree-progress" role="status">
        <span className="min-w-0 flex-1">
          {files.length.toLocaleString()} files · {directories.length.toLocaleString()} folders
          {treeQuery.loadState === 'complete' ? ' · Complete' : treeQuery.loadState === 'loading'
            ? ' · Loading; search covers loaded files.' : treeQuery.loadState === 'canceled'
              ? ' · Loading stopped; search covers loaded files.' : ' · Incomplete; search covers loaded files.'}
        </span>
        {treeQuery.isFetching ? <Button className="h-6 shrink-0 px-2 text-xs" type="button" size="sm" variant="outline" onClick={treeQuery.stop}>Stop loading</Button>
          : ['canceled', 'error', 'partial'].includes(treeQuery.loadState) ? <Button className="h-6 shrink-0 px-2 text-xs" type="button" size="sm" variant="outline" onClick={treeQuery.retry}>Retry loading</Button> : null}
      </div>
      {watchCursorQuery.data?.state === 'stale' ? (
        <div
          className="flex shrink-0 items-center gap-2 border-b border-border/50 bg-muted/20 px-2 py-1 text-xs text-muted-foreground"
          data-testid="workspace-live-updates-stale"
          role="status"
        >
          <span className="min-w-0 flex-1">Live repository updates unavailable</span>
          <Button
            className="h-6 shrink-0 px-2 text-xs text-foreground"
            onClick={() => void refreshWorkspace()}
            size="sm"
            type="button"
            variant="outline"
          >
            Refresh
          </Button>
        </div>
      ) : null}
      {treeQuery.isError ? (
        <div className="flex shrink-0 items-start gap-2 border-b border-border px-2 py-2 text-xs text-foreground" data-testid="workspace-tree-read-error" role="alert">
          <p className="min-w-0 flex-1">
            Files could not be refreshed. {treeQuery.error instanceof Error ? treeQuery.error.message : 'The file tree is unavailable.'}
            {treeQuery.data ? ' Previously loaded files are shown; use Refresh to try again.' : ' Use Refresh to try again.'}
          </p>
          {watchCursorQuery.data?.state !== 'stale' ? (
            <Button className="h-6 shrink-0 px-2 text-xs text-foreground" onClick={() => void refreshWorkspace()} size="sm" type="button" variant="outline">
              Refresh
            </Button>
          ) : null}
        </div>
      ) : null}
      {treeQuery.data?.truncated ? (
        <div
          className="mx-2 mb-1 shrink-0 rounded-sm border border-amber-500/30 bg-amber-500/10 px-2 py-1 text-[11px]"
          data-testid="workspace-tree-truncated"
          role="status"
        >
          File tree is truncated at the repository read limit.
        </div>
      ) : null}
      {capabilities && capabilities.mutation.recovery_items.length ? (
        <WorkspaceRecoveryPanel
          capabilities={capabilities}
          onResolved={handleRecoveryResolved}
          scope={scope}
        />
      ) : null}
      <WorkspaceFileActions
        disabled={!mutationsAvailable}
        error={
          actionError
          ?? (!capabilities
            ? 'Checking write access...'
            : capabilities.mutation.state !== 'available'
            ? capabilities?.mutation.reason
              ? `Read-only: ${capabilities.mutation.reason.replaceAll('_', ' ')}`
              : 'Workspace changes are currently read-only.'
            : null)
        }
        onBeginCreate={beginCreate}
        onFiles={addFiles}
        progress={{
          ...importSnapshot,
          onCancel: () => importQueue.cancelCurrent(),
          onRetry: () => void importQueue.retryRemaining(importRunner),
        }}
        rootName={treeQuery.data?.root ?? 'workspace'}
        targetPath={selectedTarget}
      />
      <WorkspaceFileTree
          className="box-border min-h-0 flex-1 px-2 py-1"
          createDraft={treeCreateDraft}
          emptyText={
            treeQuery.isError
              ? treeQuery.error instanceof Error
                ? treeQuery.error.message
                : 'Files unavailable.'
              : treeQuery.loadState === 'canceled'
                ? 'Loading stopped. Retry to browse all files.'
              : treeQuery.isLoading
                ? 'Loading files...'
                : 'No files.'
          }
          entries={[
            ...directories.map((path) => ({ kind: 'directory' as const, path })),
            ...files.map((path) => ({ kind: 'file' as const, path })),
          ]}
          onSelect={(path) => {
            const data = treeQuery.data
            if (!data || !authorityMatches) return
            onOpenResource({
              kind: 'file',
              path,
              repositoryAttachmentPublicId: data.repository_attachment_public_id,
              repositoryPublicId: data.repository_public_id,
            })
            const parent = path.split('/').slice(0, -1).join('/')
            onSelectTarget(parent)
          }}
          onExternalDrop={addDroppedFiles}
          onSelectDirectory={onSelectTarget}
          rootName={treeQuery.data?.root ?? 'workspace'}
          selectedDirectory={selectedTarget}
          selectedPath={selectedPath}
      />
    </div>
  )
}

function ChangesFilesOwnedContent({
  active,
  capabilities,
  controller,
  editorInput,
  filesTarget,
  headerNavigation,
  onCloseInput,
  onOpenResource,
  onSelectFilesTarget,
  onSaveDocument,
  scope,
}: {
  active: boolean
  capabilities?: WorkspaceMutationCapabilities
  controller: ProjectWorkspaceDocumentController
  editorInput: WorkspaceEditorInput | null
  filesTarget: string
  headerNavigation: ReactNode
  onCloseInput: () => void
  onOpenResource: (resource: OpenWorkspaceResource) => void
  onSelectFilesTarget: (path: string) => void
  onSaveDocument: (
    path: string,
    expectedRevision?: string,
    expectedAuthorityKey?: string,
  ) => Promise<boolean>
  scope: ClientSessionScope
}) {
  const containerRef = useRef<HTMLDivElement | null>(null)
  const sashDragRef = useRef<{
    pointerId: number
    startWidth: number
    startX: number
  } | null>(null)
  const [containerWidth, setContainerWidth] = useState(0)
  const [listWidth, setListWidth] = useState<number | null>(null)
  const editorOpen = editorInput !== null
  const maximumListWidth = Math.max(
    CHANGES_FILES_LIST_MIN_WIDTH,
    containerWidth - CHANGES_FILES_EDITOR_MIN_WIDTH,
  )
  const effectiveListWidth = Math.min(
    Math.max(listWidth ?? containerWidth, CHANGES_FILES_LIST_MIN_WIDTH),
    maximumListWidth,
  )

  useEffect(() => {
    const element = containerRef.current
    if (!element) return
    const updateWidth = () => setContainerWidth(element.clientWidth)
    updateWidth()
    const observer = new ResizeObserver(updateWidth)
    observer.observe(element)
    return () => observer.disconnect()
  }, [])

  const setClampedListWidth = useCallback((requestedWidth: number) => {
    setListWidth(Math.min(
      Math.max(requestedWidth, CHANGES_FILES_LIST_MIN_WIDTH),
      Math.max(
        CHANGES_FILES_LIST_MIN_WIDTH,
        (containerRef.current?.clientWidth ?? containerWidth)
          - CHANGES_FILES_EDITOR_MIN_WIDTH,
      ),
    ))
  }, [containerWidth])

  const handleSashPointerDown = useCallback((event: ReactPointerEvent<HTMLDivElement>) => {
    event.preventDefault()
    sashDragRef.current = {
      pointerId: event.pointerId,
      startWidth: effectiveListWidth,
      startX: event.clientX,
    }
    event.currentTarget.setPointerCapture(event.pointerId)
  }, [effectiveListWidth])

  const handleSashPointerMove = useCallback((event: ReactPointerEvent<HTMLDivElement>) => {
    const drag = sashDragRef.current
    if (!drag || drag.pointerId !== event.pointerId) return
    setClampedListWidth(drag.startWidth + event.clientX - drag.startX)
  }, [setClampedListWidth])

  const finishSashPointer = useCallback((event: ReactPointerEvent<HTMLDivElement>) => {
    if (sashDragRef.current?.pointerId !== event.pointerId) return
    sashDragRef.current = null
    if (event.currentTarget.hasPointerCapture(event.pointerId)) {
      event.currentTarget.releasePointerCapture(event.pointerId)
    }
  }, [])

  const handleSashKeyDown = useCallback((event: ReactKeyboardEvent<HTMLDivElement>) => {
    if (event.key === 'ArrowLeft') {
      event.preventDefault()
      setClampedListWidth(effectiveListWidth - 20)
    } else if (event.key === 'ArrowRight') {
      event.preventDefault()
      setClampedListWidth(effectiveListWidth + 20)
    } else if (event.key === 'Home') {
      event.preventDefault()
      setClampedListWidth(CHANGES_FILES_LIST_MIN_WIDTH)
    } else if (event.key === 'End') {
      event.preventDefault()
      setClampedListWidth(maximumListWidth)
    } else if (event.key === 'Enter') {
      event.preventDefault()
      setClampedListWidth(CHANGES_FILES_LIST_DEFAULT_WIDTH)
    }
  }, [effectiveListWidth, maximumListWidth, setClampedListWidth])

  const handleOpenResource = useCallback((resource: OpenWorkspaceResource) => {
    onOpenResource(resource)
  }, [onOpenResource])

  const closeEditor = useCallback(() => {
    onCloseInput()
  }, [onCloseInput])

  const listSegmentStyle = editorOpen
    ? { flex: `0 0 ${effectiveListWidth}px`, width: effectiveListWidth }
    : { flex: '1 1 0px', width: '100%' }

  return (
    <div
      className="flex h-full min-h-0 min-w-0 flex-col overflow-hidden"
      data-testid="changes-files-owned-content"
    >
      <div
        className="flex min-w-0 shrink-0 items-center border-b border-border"
        data-testid="workbench-column-chrome-row"
        style={{ height: 'var(--shell-chrome-header, 36px)' }}
      >
        <div
          className="flex h-full min-w-0 items-center overflow-hidden px-2"
          data-testid="changes-files-first-row-navigation"
          style={listSegmentStyle}
        >
          {headerNavigation}
        </div>
        {editorInput ? (
          <>
            <div className="h-full w-px shrink-0 bg-border" />
            <WorkspaceEditorHeader
              controller={controller}
              input={editorInput}
              onClose={closeEditor}
            />
          </>
        ) : null}
      </div>

      <div
        className="flex min-h-0 min-w-0 flex-1 overflow-hidden"
        data-testid="changes-files-owned-body"
        ref={containerRef}
      >
        <div
          className="min-h-0 min-w-0 overflow-hidden"
          data-testid="changes-files-resource-list"
          style={listSegmentStyle}
        >
          <TabsContent value="changes" className={dockWorkspaceContentClassName}>
            <ChangesViewerPane
              onOpenResource={handleOpenResource}
              scope={scope}
              selectedPath={
                editorInput?.kind === 'changes' ? editorInput.path : ''
              }
            />
          </TabsContent>

          <TabsContent value="files" className={dockWorkspaceContentClassName}>
            <FilesViewerPane
              active={active}
              capabilities={capabilities}
              onOpenResource={handleOpenResource}
              onSelectTarget={onSelectFilesTarget}
              scope={scope}
              selectedPath={
                editorInput?.kind === 'file' ? editorInput.path : ''
              }
              selectedTarget={filesTarget}
            />
          </TabsContent>
        </div>

        {editorOpen ? (
          <div
            aria-label="Resize Changes and Files content"
            aria-orientation="vertical"
            aria-valuemax={Math.round(maximumListWidth)}
            aria-valuemin={CHANGES_FILES_LIST_MIN_WIDTH}
            aria-valuenow={Math.round(effectiveListWidth)}
            className="relative z-10 w-px shrink-0 touch-none cursor-col-resize bg-border after:absolute after:-inset-x-2 after:inset-y-0 after:content-[''] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring"
            data-testid="changes-files-internal-sash"
            onDoubleClick={() => setClampedListWidth(CHANGES_FILES_LIST_DEFAULT_WIDTH)}
            onKeyDown={handleSashKeyDown}
            onPointerCancel={finishSashPointer}
            onPointerDown={handleSashPointerDown}
            onPointerMove={handleSashPointerMove}
            onPointerUp={finishSashPointer}
            role="separator"
            tabIndex={0}
          />
        ) : null}

        {editorInput ? (
          <div className="min-h-0 min-w-0 flex-1 overflow-hidden">
            <WorkspaceEditorContent
              capabilities={capabilities}
              controller={controller}
              input={editorInput}
              onClose={closeEditor}
              onSaveDocument={onSaveDocument}
            />
          </div>
        ) : null}
      </div>
    </div>
  )
}

const groupMessageTime = new Intl.DateTimeFormat(undefined, { hour: '2-digit', minute: '2-digit' })

function displayRoomMessage(message: PdoRoomMessage, group: GroupChat | null) {
  if (!group) return message
  const key = message.author?.key
  const agent = message.author?.kind === 'agent' && group.members.find(item =>
    item.kind === 'agent' && (key ? item.key === key : item.key === message.sender))
  const date = typeof message.timestamp === 'number' ? new Date(message.timestamp * 1000) : null
  return { ...message, sender: agent ? agent.label : message.sender,
    time: date && Number.isFinite(date.getTime()) ? groupMessageTime.format(date) : message.time }
}

function toWorkbenchMessage(message: PdoRoomMessage, selfKey?: string): WorkbenchMessage {
  const roomAttachments = normalizeRoomAttachments(message.attachments)
  const plan = isPlanMessage(message)
  return {
    id: message.type === 'message' && typeof message.id === 'number' && message.uid ? JSON.stringify([message.id, message.uid])
      : message.uid ?? message.id ?? `${message.sender}-${message.timestamp ?? message.text}`,
    raw: message,
    role: (message.author ? message.author.kind === 'person' && Boolean(selfKey) && message.author.key === selfKey
      : message.sender === 'user') ? 'user' : 'assistant',
    sender: message.sender,
    text: message.text,
    attachmentData: roomAttachmentsToAttachmentData(roomAttachments),
    isPlan: plan,
    planTitle: plan ? planTitleFromMessage(message) : undefined,
    planDescription: plan ? planDescriptionFromMessage(message) : undefined,
  }
}

function WorkbenchChatMessage({ index, message, linkRendering, onReply, groupChat, parent }: {
  groupChat?: GroupChat | null
  parent?: PdoRoomMessage
  index: number
  message: WorkbenchMessage
  linkRendering: Pick<MessageResponseProps, 'components' | 'rehypePlugins'>
  onReply?: () => void
}) {
  const kind = message.raw?.type
  if (kind === 'join' || kind === 'leave' || kind === 'approval_card') {
    return (
      <div className="py-0.5 text-center text-xs text-muted-foreground">
        {message.text}
      </div>
    )
  }

  const hasAttachments = Boolean(message.attachmentData && message.attachmentData.length > 0)
  const author = message.raw?.author
  const member = author && groupChat?.members.find(item => item.kind === author.kind && (author.key
    ? item.key === author.key
    : item.kind === 'agent' && (item.key === message.sender || item.mention === message.sender || item.label === message.sender)))
  const authorLabel = member?.kind === 'agent' ? member.label : message.sender
  const queued = (message.raw?.queued_agent_ids ?? []).map(id =>
    groupChat?.members.find(item => item.kind === 'agent' && item.key === id)?.label ?? id)
  const parentPreviewText = parent?.text.trim() ?? ''
  const replyAction = onReply && (
    <Button aria-label={`Reply to ${authorLabel || 'this message'}`} title="Reply" className="ml-auto size-6"
      size="icon-sm" type="button" variant="ghost" onClick={onReply}>
      <Reply aria-hidden="true" className="size-3.5" />
    </Button>
  )

  // Plans use Vercel AI Elements Plan — not hand-rolled cards.
  if (message.isPlan) {
    return (
      <Message className="gap-1.5" from={message.role} key={`${message.role}-${index}`}>
        <MessageContent className="w-full max-w-full gap-2 group-[.is-user]:px-0">
          <Plan className="w-full" defaultOpen>
            <PlanHeader>
              <div className="min-w-0 flex-1 space-y-1">
                <PlanTitle>{message.planTitle || 'Plan'}</PlanTitle>
                {message.sender ? (
                  <p className="text-xs text-muted-foreground">from {authorLabel}</p>
                ) : null}
              </div>
              {replyAction}
              <PlanTrigger />
            </PlanHeader>
            <PlanContent className="space-y-3">
              {message.planDescription ? (
                <PlanDescription>{message.planDescription}</PlanDescription>
              ) : null}
              {message.text.trim() ? (
                <div style={typographyStyle('ui.body')}>
                  <MessageResponse {...linkRendering} className="[&_li]:leading-[1.45] [&_p]:leading-[1.45]">
                    {message.text}
                  </MessageResponse>
                </div>
              ) : null}
              {hasAttachments ? (
                <Attachments variant="list">
                  {message.attachmentData!.map((attachment) => (
                    <Attachment data={attachment} key={attachment.id}>
                      <AttachmentPreview />
                    </Attachment>
                  ))}
                </Attachments>
              ) : null}
            </PlanContent>
          </Plan>
        </MessageContent>
      </Message>
    )
  }

  return (
    <Message className="pdo-thread-message" from={message.role} key={`${message.role}-${index}`}>
      <GroupAvatar member={member} label={authorLabel ?? ''} />
      <MessageContent
        className="pdo-thread-message-content"
        style={typographyStyle('ui.body')}
      >
        {authorLabel && <GroupByline member={member} kind={author?.kind} label={authorLabel}
          time={message.raw?.time} isSelf={message.role === 'user'} reply={replyAction} />}
        {parent && (groupChat ? (
          <blockquote className="pdo-thread-reply-context" data-slot="thread-reply-context">
            <span className="pdo-thread-reply-context-label">Reply to {parent.sender}</span>
            {parentPreviewText && <span className="pdo-thread-reply-context-excerpt">{parentPreviewText}</span>}
          </blockquote>
        ) : (
          <div className="truncate border-l-2 pl-2 text-xs text-muted-foreground">
            Reply to {parent.sender} · {parent.text}
          </div>
        ))}
        {message.reasoning && (
          <Reasoning className="mb-2.5" defaultOpen={false} duration={14}>
            <ReasoningTrigger />
            <ReasoningContent>{message.reasoning}</ReasoningContent>
          </Reasoning>
        )}
        {message.text.trim() ? (
          <MessageResponse {...linkRendering} className="[&_li]:leading-[1.45] [&_p]:leading-[1.45]">
            {message.text}
          </MessageResponse>
        ) : null}
        <GroupDelivery names={queued} />
        {hasAttachments ? (
          <Attachments className="mt-1.5" variant="grid">
            {message.attachmentData!.map((attachment) => (
              <Attachment data={attachment} key={attachment.id}>
                <AttachmentPreview />
              </Attachment>
            ))}
          </Attachments>
        ) : null}
        {message.tool && (
          <Tool className="mt-2.5" defaultOpen={false}>
            <ToolHeader
              state="output-available"
              title={message.tool.name}
              toolName={message.tool.name}
              type="dynamic-tool"
            />
            <ToolContent>
              <ToolInput input={message.tool.input} />
              <ToolOutput errorText={undefined} output={message.tool.output} />
            </ToolContent>
          </Tool>
        )}
        {message.sources && (
          <Sources className="mt-2.5">
            <SourcesTrigger count={message.sources.length} />
            <SourcesContent>
              {message.sources.map((source) => (
                <Source href={source.href} key={source.href} title={source.title} />
              ))}
            </SourcesContent>
          </Sources>
        )}
      </MessageContent>
    </Message>
  )
}

function blobToBase64(blob: Blob): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader()
    reader.onerror = () => reject(new Error('Could not read audio sample.'))
    reader.onloadend = () => {
      const value = String(reader.result ?? '')
      resolve(value.includes(',') ? value.split(',')[1] : value)
    }
    reader.readAsDataURL(blob)
  })
}

function routeWithSearchParams(route: string, params: URLSearchParams) {
  const query = params.toString()
  return query ? `${route}?${query}` : route
}

function searchWithoutPresentation(params: URLSearchParams) {
  const next = new URLSearchParams(params)
  next.delete('presentation')
  return next
}

function searchForChatRoute(params: URLSearchParams) {
  const next = searchWithoutPresentation(params)
  next.delete('chat')
  return next
}

function workspaceMutationErrorShape(error: unknown) {
  const fallback = {
    code: error instanceof PdoApiError && error.status === 409
      ? 'workspace_revision_conflict'
      : 'workspace_write_failed',
    message: error instanceof Error ? error.message : 'The workspace file could not be saved.',
  }
  if (!(error instanceof Error)) return fallback
  try {
    const parsed = JSON.parse(error.message) as {
      code?: unknown
      current_revision?: unknown
      message?: unknown
      recovery_id?: unknown
    }
    if (typeof parsed.code !== 'string' || typeof parsed.message !== 'string') return fallback
    return {
      code: parsed.code,
      current_revision: typeof parsed.current_revision === 'string'
        ? parsed.current_revision
        : undefined,
      message: parsed.message,
      recovery_id: typeof parsed.recovery_id === 'string' ? parsed.recovery_id : undefined,
    }
  } catch {
    return fallback
  }
}

function WorkbenchShell({
  requestedChatHash,
  routeDockFeature,
}: {
  requestedChatHash: string | null
  routeDockFeature: DockFeatureSlug | null
}) {
  const scope = useSessionScope()
  const { account } = useAuth()
  const createSession = useCreateChatSession()
  const queryClient = useQueryClient()
  const location = useLocation()
  const navigate = useNavigate()
  const [searchParams, setSearchParams] = useSearchParams()
  const sessionChatsQuery = useQuery({
    queryKey: projectSessionChatsQueryKey(scope),
    queryFn: () => listProjectSessionChats(scope),
  })
  const conversationTitle = useQuery({
    queryKey: ['conversation', scope.organizationPublicId, scope.projectPublicId, scope.sessionHash],
    queryFn: () => getConversation(scope.sessionHash, scope),
  })
  const requestedChat = requestedChatHash
    ? sessionChatsQuery.data?.items.find((chat) => chat.chatHash === requestedChatHash)
    : undefined
  const firstOpenChat = firstOpenProjectSessionChat(sessionChatsQuery.data?.items)
  const activeChat = requestedChat?.isOpen && !requestedChat.archivedAt
    ? requestedChat
    : firstOpenChat
  const activeChatHash = activeChat?.chatHash ?? ''
  const roomTitle = conversationTitle.data?.title?.trim()
  const chatTabs = useMemo(() => openChatTabs(sessionChatsQuery.data?.items).map((tab) =>
    tab.isMain && tab.title === 'Main' && roomTitle ? { ...tab, title: roomTitle } : tab),
  [roomTitle, sessionChatsQuery.data?.items])
  const managedChatTransitionRef = useRef<string | null>(null)
  const chatTransitionLockRef = useRef(false)
  const routeContextSyncGenerationRef = useRef(0)
  const chatRouteLifecycleRef = useRef({
    mounted: true,
    routeIdentity: '',
  })
  chatRouteLifecycleRef.current.routeIdentity = [
    location.key,
    location.pathname,
    location.search,
    location.hash,
    scope.organizationPublicId,
    scope.projectPublicId,
    scope.sessionHash,
  ].join('\u0000')
  const [chatTransitionPending, setChatTransitionPending] = useState(false)
  const [historyNavigationRevision, setHistoryNavigationRevision] = useState(0)
  const pendingClosedChatFocusRef = useRef<{
    closedHash: string
    originRouteIdentity: string
    targetHash: string
  } | null>(null)
  const workspaceAuthorityKey = useMemo(
    () => createWorkspaceAuthorityKey(scope),
    [scope.organizationPublicId, scope.projectPublicId, scope.sessionHash],
  )
  const requestActiveChatContext = useCallback((chatHash: string, signal?: AbortSignal) =>
    setUserActiveContext({
      chatHash,
      organizationPublicId: scope.organizationPublicId,
      projectPublicId: scope.projectPublicId,
      sessionHash: scope.sessionHash,
      signal,
    }), [
    scope.organizationPublicId,
    scope.projectPublicId,
    scope.sessionHash,
  ])
  const persistActiveChatContext = useCallback(async (chatHash: string) => {
    const nextAccount = await requestActiveChatContext(chatHash)
    queryClient.setQueryData(QUERY_KEYS.user.account, nextAccount)
    return nextAccount
  }, [queryClient, requestActiveChatContext])
  const captureChatTransitionOrigin = useCallback(
    () => chatRouteLifecycleRef.current.routeIdentity,
    [],
  )
  const isChatTransitionOriginCurrent = useCallback((originRouteIdentity: string) => {
    const lifecycle = chatRouteLifecycleRef.current
    return lifecycle.mounted && lifecycle.routeIdentity === originRouteIdentity
  }, [])
  useEffect(() => {
    chatRouteLifecycleRef.current.mounted = true
    return () => {
      chatRouteLifecycleRef.current.mounted = false
    }
  }, [])
  useEffect(() => {
    const releaseManagedTransition = () => {
      managedChatTransitionRef.current = null
      setHistoryNavigationRevision((revision) => revision + 1)
    }
    window.addEventListener('popstate', releaseManagedTransition)
    return () => window.removeEventListener('popstate', releaseManagedTransition)
  }, [])
  const workbenchGridRef = useRef<HTMLDivElement | null>(null)
  const resultReader = useRef<AbortController | null>(null)
  const workDockToggle = useRef<HTMLButtonElement>(null)
  const expandDockButtonRef = useRef<HTMLButtonElement | null>(null)
  const wasDockFullscreenRef = useRef(false)
  const isMobile = useIsMobile()
  const [threadsDrawerOpen, setThreadsDrawerOpen] = useState(false)
  const [desktopThreadsOpen, setDesktopThreadsOpen] = useState<boolean | null>(null)
  const threadToggle = useRef<HTMLButtonElement>(null)
  const [focusThreadSearch, setFocusThreadSearch] = useState(false)
  const threadWorkspace = useRef<HTMLDivElement>(null)
  const [threadWorkspaceWidth, setThreadWorkspaceWidth] = useState(0)
  useEffect(() => {
    const shell = threadWorkspace.current
    if (!shell) return
    const observer = new ResizeObserver(() => { if (shell.clientWidth) setThreadWorkspaceWidth(shell.clientWidth) })
    setThreadWorkspaceWidth(shell.clientWidth)
    observer.observe(shell)
    return () => observer.disconnect()
  }, [])
  const viewScope = useMemo(() => ({
    userId: account?.user.id ?? '', organizationPublicId: scope.organizationPublicId,
    projectPublicId: scope.projectPublicId, sessionHash: scope.sessionHash, chatHash: activeChatHash,
  }), [account?.user.id, scope.organizationPublicId, scope.projectPublicId, scope.sessionHash, activeChatHash])
  const viewKey = workbenchViewKey(viewScope)
  const viewActions = useMemo(() => createWorkbenchViewActions(viewScope), [viewScope])
  const [viewSnapshot, setViewSnapshot] = useState(() => ({ key: viewKey, view: getWorkbenchView(viewScope) }))
  useEffect(() => subscribeWorkbenchScope(viewScope, ({ view }) => setViewSnapshot({ key: viewKey, view })), [viewScope, viewKey])
  const view = viewSnapshot.key === viewKey ? viewSnapshot.view : getWorkbenchView(viewScope)
  const updateView = useCallback((patch: Partial<WorkbenchView>) => viewActions.update(patch), [viewActions])
  const [dockDrag, setDockDrag] = useState<(ThreadDockDragState & { originContext: string }) | null>(null)
  const currentCanvasIds = view.canvases.map((canvas) => canvas.id).join(',')
  const linkScope = useMemo(() => ({
    origin: window.location.origin,
    filesPath: projectProjectFilesRoute(scope),
    browserPath: projectSessionActivityRoute({ ...scope, activity: 'browser' }),
    chatPath: activeChatHash ? projectSessionChatRoute({ ...scope, chatHash: activeChatHash }) : '',
    chatHash: activeChatHash,
    canvasIds: currentCanvasIds ? currentCanvasIds.split(',') : [],
  }), [scope, activeChatHash, currentCanvasIds])
  const linkRendering = useMemo(() => workDockMarkdown(linkScope), [linkScope])
  const hasWork = view.destination !== 'none'
  const isDockFullscreen = routeDockFeature !== null
  const settingsSection = routeDockFeature ? null : threadAiSettingsSection(searchParams.get('setup'))
  const presentedMode = settingsSection ? 'computer' : 'workspace'
  const workspaceHidden = presentedMode === 'computer'
  const dockGeometry = threadDockGeometry(threadWorkspaceWidth, view.dockPercent, !view.dockResized)
  const dockIsDrawer = isMobile || (threadWorkspaceWidth > 0 && !dockGeometry.paired)
  const dockDragContext = `${viewKey ?? ''}|${location.key}|${location.pathname}${location.search}|${dockIsDrawer ? 'drawer' : 'desktop'}|${threadWorkspaceWidth}|${workspaceHidden ? 'hidden' : 'shown'}|${isDockFullscreen ? 'fullscreen' : 'split'}|${hasWork ? 'work' : 'none'}|${view.destination}`
  const activeDockDrag = dockDrag && dockDrag.originContext === dockDragContext ? dockDrag : null
  useEffect(() => { setDockDrag(null) }, [dockDragContext])
  const effectiveDockWidth = activeDockDrag?.previewWidth ?? dockGeometry.width
  const listBounds = threadListBounds(threadWorkspaceWidth -
    (hasWork && !dockIsDrawer ? effectiveDockWidth + THREAD_DOCK_DIVIDER_PX : 0), view.threadListWidth)
  const threadsUseDrawer = isMobile || (threadWorkspaceWidth > 0 && !listBounds.width)
  // The URL owns setup, so Back, reload and the return button all select the same surface.
  useEffect(() => {
    if (viewKey && !routeDockFeature) updateView({ mode: presentedMode })
  }, [viewKey, routeDockFeature, presentedMode, updateView])
  const threadsRequested = searchParams.get(PROJECT_THREADS_PARAM) === '1'
  const threadsVisible = !workspaceHidden && !isDockFullscreen && (threadsUseDrawer
    ? threadsDrawerOpen || (threadsRequested && !hasWork)
    : threadsRequested || (desktopThreadsOpen ?? true))
  useEffect(() => { setThreadsDrawerOpen(false); setFocusThreadSearch(false) }, [scope.projectPublicId, scope.sessionHash, presentedMode, view.destination])
  const clearThreadRequest = () => {
    if (!threadsRequested) return
    const next = new URLSearchParams(searchParams)
    next.delete(PROJECT_THREADS_PARAM)
    setSearchParams(next, { replace: true })
  }
  const closeThreads = () => {
    if (threadsUseDrawer) setThreadsDrawerOpen(false)
    else setDesktopThreadsOpen(false)
    clearThreadRequest()
    setFocusThreadSearch(false)
    requestAnimationFrame(() => threadToggle.current?.focus())
  }
  const selectThread = (current: boolean) => {
    setFocusThreadSearch(false)
    if (threadsUseDrawer) {
      setThreadsDrawerOpen(false)
      if (current) clearThreadRequest()
    }
    requestAnimationFrame(() => threadToggle.current?.focus())
  }
  const conversationHidden = workspaceHidden || isDockFullscreen
  const workHidden = workspaceHidden || !hasWork
  function returnToThread() {
    const next = new URLSearchParams(searchParams)
    next.delete('setup')
    setSearchParams(next, { replace: true })
  }
  const activeDockTab: DockTabId = routeDockFeature ? dockTabForFeature(routeDockFeature)
    : view.destination === 'image' ? 'imageViewer'
      : ['browser', 'tasker', 'notes', 'terminal', 'reactFlow', 'jsonEditor'].includes(view.destination)
        ? view.destination as DockTabId : 'tasker'
  const selectDestination = useCallback((destination: WorkDestination) => {
    resultReader.current?.abort()
    updateView({ destination, focus: destination === 'none' ? 'conversation' : 'work' })
  }, [updateView])
  const activeDockFeature = dockSlugForTab(activeDockTab)
  const activeDockScope = useMemo(
    () => createSessionFeatureScope(scope, activeDockFeature),
    [
      activeDockFeature,
      scope.organizationPublicId,
      scope.projectPublicId,
      scope.sessionHash,
    ],
  )
  const canonicalChatUrl = useMemo(
    () => activeChatHash ? routeWithSearchParams(
      projectSessionChatRoute({ ...scope, chatHash: activeChatHash }),
      searchForChatRoute(searchParams),
    ) : '',
    [
      activeChatHash,
      scope.organizationPublicId,
      scope.projectPublicId,
      scope.sessionHash,
      searchParams,
    ],
  )
  useEffect(() => {
    const managedTarget = managedChatTransitionRef.current
    if (managedTarget !== null) {
      if (
        requestedChatHash === managedTarget
        && activeChatHash === managedTarget
      ) {
        managedChatTransitionRef.current = null
      }
      return
    }
    if (
      routeDockFeature !== null
      || !canonicalChatUrl
      || requestedChatHash === activeChatHash
    ) return
    navigate(canonicalChatUrl, { replace: true })
  }, [
    activeChatHash,
    canonicalChatUrl,
    navigate,
    requestedChatHash,
    routeDockFeature,
  ])
  useEffect(() => {
    const generation = ++routeContextSyncGenerationRef.current
    const currentAccount = queryClient.getQueryData<UserAccount>(QUERY_KEYS.user.account)
    if (
      !activeChatHash
      || requestedChatHash !== activeChatHash
      || chatTransitionPending
      || managedChatTransitionRef.current !== null
      || (
        currentAccount?.organization?.public_id === scope.organizationPublicId
        && currentAccount.project?.project_id === scope.projectPublicId
        && currentAccount.chat_session?.session_hash === scope.sessionHash
        && currentAccount.chat_session?.chat_hash === activeChatHash
      )
    ) return

    let cancelled = false
    void requestActiveChatContext(activeChatHash)
      .then((nextAccount) => {
        if (
          cancelled
          || generation !== routeContextSyncGenerationRef.current
        ) return
        queryClient.setQueryData(QUERY_KEYS.user.account, nextAccount)
      })
      .catch((error) => {
        if (
          cancelled
          || generation !== routeContextSyncGenerationRef.current
        ) return
        notify.error(error instanceof Error
          ? `Could not synchronize the active chat: ${error.message}`
          : 'Could not synchronize the active chat.')
      })
    return () => {
      cancelled = true
    }
  }, [
    account?.chat_session?.chat_hash,
    account?.chat_session?.session_hash,
    account?.organization?.public_id,
    account?.project?.project_id,
    activeChatHash,
    chatTransitionPending,
    historyNavigationRevision,
    queryClient,
    requestActiveChatContext,
    requestedChatHash,
    scope.organizationPublicId,
    scope.projectPublicId,
    scope.sessionHash,
  ])
  useEffect(() => {
    const pending = pendingClosedChatFocusRef.current
    if (!pending) return
    if (!isChatTransitionOriginCurrent(pending.originRouteIdentity)) {
      pendingClosedChatFocusRef.current = null
      return
    }
    if (chatTabs.some((chat) => chat.chatHash === pending.closedHash)) return
    const targetChat = chatTabs.find((chat) => chat.chatHash === pending.targetHash)
    if (!targetChat) {
      pendingClosedChatFocusRef.current = null
      return
    }
    const frame = window.requestAnimationFrame(() => {
      const focusTarget = document.querySelector<HTMLElement>(
        `[data-testid="chat-column-tabs-row"] [role="tab"][data-chat-hash="${CSS.escape(targetChat.chatHash)}"]`,
      )
      focusTarget?.focus()
      pendingClosedChatFocusRef.current = null
    })
    return () => window.cancelAnimationFrame(frame)
  }, [chatTabs, isChatTransitionOriginCurrent])
  const closeDockFullscreen = useCallback(() => {
    if (!canonicalChatUrl) return
    const target = new URL(canonicalChatUrl, window.location.origin)
    if (view.mode === 'computer' && !target.searchParams.has('setup')) target.searchParams.set('setup', 'catalog')
    navigate(target.pathname + target.search, { replace: true })
  }, [canonicalChatUrl, navigate, view.mode])
  const expandDock = useCallback(() => {
    if (!activeChatHash) return
    const dockSearch = searchWithoutPresentation(searchParams)
    dockSearch.set('chat', activeChatHash)
    navigate(routeWithSearchParams(
      projectSessionActivityRoute({
        ...scope,
        activity: activeDockFeature,
      }),
      dockSearch,
    ))
  }, [activeChatHash, activeDockFeature, navigate, scope, searchParams])
  const openDockWindow = useCallback(() => {
    if (!activeChatHash) return
    const popupSearch = new URLSearchParams(searchParams)
    popupSearch.set('presentation', 'window')
    popupSearch.set('chat', activeChatHash)
    const route = routeWithSearchParams(
      projectSessionActivityRoute({
        ...scope,
        activity: activeDockFeature,
      }),
      popupSearch,
    )
    const targetUrl = new URL(route, window.location.origin).toString()
    const popup = window.open(
      '',
      scopedDockWindowName(scope),
      'popup=yes,width=1200,height=800,resizable=yes,scrollbars=yes',
    )
    if (!popup) {
      notify.error(`The browser blocked the ${activeDockScope.feature} dock window.`)
      return
    }
    popup.opener = null
    popup.location.replace(targetUrl)
    popup.focus()
  }, [activeChatHash, activeDockFeature, activeDockScope.feature, scope, searchParams])
  const acquireChatTransition = useCallback(() => {
    if (chatTransitionLockRef.current) return false
    chatTransitionLockRef.current = true
    setChatTransitionPending(true)
    return true
  }, [])
  const releaseChatTransition = useCallback(() => {
    chatTransitionLockRef.current = false
    if (chatRouteLifecycleRef.current.mounted) setChatTransitionPending(false)
  }, [])
  const selectChildChat = useCallback(async (chatHash: string) => {
    if (chatHash === activeChatHash || !acquireChatTransition()) return
    setPlanChatHash(null)
    const originRouteIdentity = captureChatTransitionOrigin()
    try {
      await persistActiveChatContext(chatHash)
      if (!isChatTransitionOriginCurrent(originRouteIdentity)) return
      managedChatTransitionRef.current = chatHash
      navigate(routeWithSearchParams(
        projectSessionChatRoute({ ...scope, chatHash }),
        searchForChatRoute(searchParams),
      ))
    } catch (error) {
      if (isChatTransitionOriginCurrent(originRouteIdentity)) {
        notify.error(error instanceof Error ? error.message : 'Could not switch chats.')
      }
    } finally {
      releaseChatTransition()
    }
  }, [
    acquireChatTransition,
    activeChatHash,
    captureChatTransitionOrigin,
    isChatTransitionOriginCurrent,
    navigate,
    releaseChatTransition,
    persistActiveChatContext,
    scope,
    searchParams,
  ])
  const createChildChat = useMutation({
    mutationFn: (_originRouteIdentity: string) => {
      if (chatTabs.length >= MAX_OPEN_SESSION_CHATS) {
        throw new Error('Maximum of four chats reached. Close a chat before creating another.')
      }
      return createProjectSessionChat(scope)
    },
    onSuccess: async (chat, originRouteIdentity) => {
      await queryClient.invalidateQueries({
        queryKey: projectSessionChatsQueryKey(scope),
      })
      if (!isChatTransitionOriginCurrent(originRouteIdentity)) return
      try {
        await persistActiveChatContext(chat.chatHash)
        if (!isChatTransitionOriginCurrent(originRouteIdentity)) return
        managedChatTransitionRef.current = chat.chatHash
        navigate(routeWithSearchParams(
          projectSessionChatRoute({ ...scope, chatHash: chat.chatHash }),
          searchForChatRoute(searchParams),
        ))
      } catch (error) {
        if (isChatTransitionOriginCurrent(originRouteIdentity)) {
          notify.error(error instanceof Error
            ? `The chat was created, but could not be opened: ${error.message}`
            : 'The chat was created, but could not be opened.')
        }
      }
    },
    onError: (error, originRouteIdentity) => {
      if (isChatTransitionOriginCurrent(originRouteIdentity)) {
        notify.error(error instanceof Error ? error.message : 'Could not create the chat.')
      }
    },
    onSettled: releaseChatTransition,
  })
  const startCreateChildChat = useCallback(() => {
    if (!acquireChatTransition()) return
    setPlanChatHash(null)
    createChildChat.mutate(captureChatTransitionOrigin())
  }, [acquireChatTransition, captureChatTransitionOrigin, createChildChat])
  const changeChatOpenState = useMutation({
    mutationFn: ({ chatHash, isOpen }: { chatHash: string; isOpen: boolean }) =>
      updateProjectSessionChat(scope, chatHash, { isOpen }),
    onSuccess: (updated) => {
      queryClient.setQueryData<{
        items: ProjectSessionChat[]
        openChatHashes: string[] | null
      }>(projectSessionChatsQueryKey(scope), (current) => {
        if (!current) return current
        const items = current.items.map((chat) => chat.chatHash === updated.chatHash
          ? updated
          : chat)
        return {
          ...current,
          items,
          openChatHashes: items
            .filter((chat) => chat.isOpen && !chat.archivedAt)
            .map((chat) => chat.chatHash),
        }
      })
    },
    onSettled: () => {
      void queryClient.invalidateQueries({ queryKey: projectSessionChatsQueryKey(scope) })
    },
  })
  const reorderChildChats = useMutation({
    mutationFn: (chatHashes: string[]) => reorderProjectSessionChats(scope, chatHashes),
    onMutate: async (chatHashes) => {
      const queryKey = projectSessionChatsQueryKey(scope)
      await queryClient.cancelQueries({ queryKey })
      const previous = queryClient.getQueryData<ProjectSessionChats>(queryKey)
      queryClient.setQueryData<ProjectSessionChats>(queryKey, (current) => {
        if (!current) return current
        const openSlots = current.items
          .filter((chat) => chat.isOpen && !chat.archivedAt)
          .map((chat) => chat.position)
          .sort((left, right) => left - right)
        const positionByHash = new Map(
          chatHashes.map((chatHash, index) => [chatHash, openSlots[index]]),
        )
        return {
          ...current,
          items: current.items.map((chat) => {
            const position = positionByHash.get(chat.chatHash)
            return position === undefined ? chat : { ...chat, position }
          }),
          openChatHashes: [...chatHashes],
        }
      })
      return previous
    },
    onError: (error, _chatHashes, previous) => {
      if (previous) {
        queryClient.setQueryData(projectSessionChatsQueryKey(scope), previous)
      }
      notify.error(error instanceof Error ? error.message : 'Could not reorder the chats.')
    },
    onSuccess: (updated) => {
      queryClient.setQueryData(projectSessionChatsQueryKey(scope), updated)
    },
    onSettled: () => {
      void queryClient.invalidateQueries({ queryKey: projectSessionChatsQueryKey(scope) })
      releaseChatTransition()
    },
  })
  const startReorderChildChats = useCallback((chatHashes: string[]) => {
    if (!acquireChatTransition()) return
    reorderChildChats.mutate(chatHashes)
  }, [acquireChatTransition, reorderChildChats])
  const closeChildChat = useCallback(async (chatHash: string) => {
    const closingIndex = chatTabs.findIndex((chat) => chat.chatHash === chatHash)
    const closingChat = chatTabs[closingIndex]
    if (
      !closingChat
      || chatTabs.length <= 1
      || createChildChat.isPending
      || changeChatOpenState.isPending
      || reorderChildChats.isPending
      || !acquireChatTransition()
    ) return
    const originRouteIdentity = captureChatTransitionOrigin()
    const adjacentChat = chatTabs[closingIndex - 1] ?? chatTabs[closingIndex + 1]
    const closingActiveChat = chatHash === activeChatHash
    if (closingActiveChat) setPlanChatHash(null)
    pendingClosedChatFocusRef.current = {
      closedHash: chatHash,
      originRouteIdentity,
      targetHash: adjacentChat.chatHash,
    }
    if (closingActiveChat) managedChatTransitionRef.current = adjacentChat.chatHash
    let activeContextChanged = false
    try {
      if (closingActiveChat) {
        await persistActiveChatContext(adjacentChat.chatHash)
        activeContextChanged = true
      }
      await changeChatOpenState.mutateAsync({ chatHash, isOpen: false })
      if (closingActiveChat && isChatTransitionOriginCurrent(originRouteIdentity)) {
        navigate(routeWithSearchParams(
          projectSessionChatRoute({ ...scope, chatHash: adjacentChat.chatHash }),
          searchForChatRoute(searchParams),
        ), { replace: true })
      } else if (closingActiveChat) {
        managedChatTransitionRef.current = null
        pendingClosedChatFocusRef.current = null
      }
    } catch (error) {
      pendingClosedChatFocusRef.current = null
      managedChatTransitionRef.current = null
      if (
        closingActiveChat
        && activeContextChanged
        && isChatTransitionOriginCurrent(originRouteIdentity)
      ) {
        try {
          await persistActiveChatContext(chatHash)
        } catch {
          // The original failure remains the actionable error shown below.
        }
      }
      if (isChatTransitionOriginCurrent(originRouteIdentity)) {
        notify.error(error instanceof Error ? error.message : 'Could not close the chat.')
      }
    } finally {
      releaseChatTransition()
    }
  }, [
    acquireChatTransition,
    activeChatHash,
    captureChatTransitionOrigin,
    changeChatOpenState,
    chatTabs,
    createChildChat.isPending,
    isChatTransitionOriginCurrent,
    navigate,
    persistActiveChatContext,
    releaseChatTransition,
    reorderChildChats.isPending,
    scope,
    searchParams,
  ])
  const reopenChildChat = useCallback(async (chat: ProjectSessionChat) => {
    if (!acquireChatTransition()) return
    if (chat.chatHash !== activeChatHash) setPlanChatHash(null)
    const originRouteIdentity = captureChatTransitionOrigin()
    try {
      if (!chat.isOpen) {
        await changeChatOpenState.mutateAsync({ chatHash: chat.chatHash, isOpen: true })
      }
      if (
        chat.chatHash !== activeChatHash
        && isChatTransitionOriginCurrent(originRouteIdentity)
      ) {
        await persistActiveChatContext(chat.chatHash)
        if (!isChatTransitionOriginCurrent(originRouteIdentity)) return
        managedChatTransitionRef.current = chat.chatHash
        navigate(routeWithSearchParams(
          projectSessionChatRoute({ ...scope, chatHash: chat.chatHash }),
          searchForChatRoute(searchParams),
        ))
      }
    } catch (error) {
      if (isChatTransitionOriginCurrent(originRouteIdentity)) {
        notify.error(error instanceof Error ? error.message : 'Could not open the chat.')
      }
    } finally {
      releaseChatTransition()
    }
  }, [
    acquireChatTransition,
    activeChatHash,
    captureChatTransitionOrigin,
    changeChatOpenState,
    isChatTransitionOriginCurrent,
    navigate,
    persistActiveChatContext,
    releaseChatTransition,
    scope,
    searchParams,
  ])
  const [activeAuxiliaryTab, setActiveAuxiliaryTab] = useState<AuxiliaryTabId>('files')
  const fileView = searchParams.get('fileView')
  useEffect(() => {
    if (!viewKey || routeDockFeature) return
    if (fileView === 'working-folder') {
      setActiveAuxiliaryTab('files')
      selectDestination('files')
    } else if (fileView === 'images') {
      selectDestination('image')
    }
  }, [fileView, routeDockFeature, selectDestination, viewKey])
  function openThreadTool(destination: WorkDestination) {
    if (destination === 'files') setActiveAuxiliaryTab('files')
    if (fileView) {
      const next = new URLSearchParams(searchParams)
      next.delete('fileView')
      setSearchParams(next, { replace: true })
    }
    selectDestination(destination)
  }
  function closeWorkDock() {
    setDockDrag(null)
    openThreadTool('none')
    requestAnimationFrame(() => workDockToggle.current?.focus())
  }
  function toggleWorkDock() {
    setDockDrag(null)
    if (hasWork) closeWorkDock()
    else selectDestination(view.lastWorkDestination)
  }
  function previewDockDrag(originContext: string, requestedWidth: number) {
    if (originContext !== dockDragContext || dockIsDrawer || workspaceHidden || isDockFullscreen || !threadWorkspaceWidth || !hasWork) return
    const next = threadDockDragState(threadWorkspaceWidth, requestedWidth)
    if (!next.paired) return
    setDockDrag({ ...next, originContext })
  }
  function commitDockDrag(originContext: string, requestedWidth: number) {
    if (originContext !== dockDragContext || dockIsDrawer || workspaceHidden || isDockFullscreen || !threadWorkspaceWidth || !hasWork) {
      setDockDrag(null)
      return
    }
    const next = threadDockDragState(threadWorkspaceWidth, requestedWidth)
    setDockDrag(null)
    if (!next.paired) return
    if (next.armed) {
      closeWorkDock()
      return
    }
    updateView({ dockPercent: next.percent, dockResized: true, dockRestorePercent: null })
  }
  function cancelDockDrag() {
    setDockDrag(null)
  }
  function selectWorkTab(tab: string) {
    const canvas = view.canvases.find((item) => item.id === tab)
    if (canvas) {
      updateView({ destination: 'canvas', activeCanvasId: canvas.id, focus: 'work' })
    } else if (['projectFiles', 'browser', 'activity', 'files', 'image'].includes(tab)) {
      openThreadTool(tab as WorkDestination)
    }
  }
  function addWorkCanvas() {
    const canvas: ThreadCanvas = {
      id: crypto.randomUUID(), number: Math.max(0, ...view.canvases.map((item) => item.number)) + 1,
      notes: '', x: 0, y: 0,
    }
    updateView({ destination: 'canvas', focus: 'work', canvases: [...view.canvases, canvas], activeCanvasId: canvas.id })
  }
  function changeWorkCanvas(id: string, patch: Partial<Pick<ThreadCanvas, 'notes' | 'x' | 'y'>>) {
    const current = getWorkbenchView(viewScope)
    updateView({ canvases: current.canvases.map((canvas) => canvas.id === id ? { ...canvas, ...patch } : canvas) })
  }
  function closeWorkCanvas(id: string) {
    const canvasIndex = view.canvases.findIndex((canvas) => canvas.id === id)
    const remaining = view.canvases.filter((canvas) => canvas.id !== id)
    const next = remaining[Math.min(canvasIndex, remaining.length - 1)]
    updateView({ canvases: remaining, activeCanvasId: next?.id ?? null, destination: next ? 'canvas' : 'projectFiles' })
  }
  function openLinkedWork(event: ReactMouseEvent) {
    if (!viewKey || event.defaultPrevented || event.button !== 0 || event.altKey || event.metaKey || event.ctrlKey || event.shiftKey) return
    const link = event.target instanceof Element ? event.target.closest<HTMLAnchorElement>('a[href]') : null
    if (!link || link.hasAttribute('download')) return
    const target = threadDockLink(link.href, linkScope)
    if (!target) return
    event.preventDefault()
    event.stopPropagation()
    if (target.kind === 'canvas') selectWorkTab(target.canvasId)
    else if (target.kind === 'file') updateView({ destination: 'projectFiles', projectFileId: target.assetId, focus: 'work' })
    else openThreadTool('browser')
  }
  const [workspaceFilesTarget, setWorkspaceFilesTarget] = useState('')
  const workspaceDocumentsRef = useRef<ProjectWorkspaceDocumentController | null>(null)
  if (!workspaceDocumentsRef.current) {
    workspaceDocumentsRef.current = new ProjectWorkspaceDocumentController()
  }
  const workspaceDocuments = workspaceDocumentsRef.current
  useProjectWorkspaceDirtyGuard(workspaceDocuments)
  const [editorInput, setEditorInput] = useState<WorkspaceEditorInput | null>(null)
  const [workspaceDialog, setWorkspaceDialog] = useState<(
    WorkspaceDocumentDialogRequest & { authorityKey: string; input: WorkspaceEditorInput | null; openResultKey?: string }
  ) | null>(null)
  const currentEditorInput = editorInput?.scopeKey === workspaceAuthorityKey
    ? editorInput
    : null
  const workspaceCapabilitiesQuery = useQuery({
    queryKey: QUERY_KEYS.projectWorkspace.capabilities(scope),
    queryFn: () => getProjectWorkspaceCapabilities(scope),
    refetchOnWindowFocus: false,
  })
  const workspaceWatchCursorQuery = useQuery<ProjectWorkspaceWatchCursor | null>({
    enabled: false,
    queryFn: async () => null,
    queryKey: QUERY_KEYS.projectWorkspace.watchCursor(scope),
  })
  const workspaceMutationAuthorityKey = useMemo(() => {
    const capabilities = workspaceCapabilitiesQuery.data
    if (!capabilities) return currentEditorInput?.authorityKey ?? workspaceAuthorityKey
    return createWorkspaceAuthorityKey({
      organizationPublicId: scope.organizationPublicId,
      projectPublicId: scope.projectPublicId,
      repositoryAttachmentPublicId: capabilities.repository_attachment_public_id,
      repositoryPublicId: capabilities.repository_public_id,
      sessionHash: scope.sessionHash,
    })
  }, [
    currentEditorInput?.authorityKey,
    scope.organizationPublicId,
    scope.projectPublicId,
    scope.sessionHash,
    workspaceAuthorityKey,
    workspaceCapabilitiesQuery.data,
  ])
  const workspaceMutationAuthorityKeyRef = useRef(workspaceMutationAuthorityKey)
  useEffect(() => {
    workspaceMutationAuthorityKeyRef.current = workspaceMutationAuthorityKey
  }, [workspaceMutationAuthorityKey])
  const previousWorkspaceAttachmentRef = useRef<string | null>(null)
  const previousWorkspaceMutationAuthorityKeyRef = useRef(workspaceMutationAuthorityKey)
  const workspaceReconcileSequenceRef = useRef(0)
  useEffect(() => {
    setWorkspaceFilesTarget('')
  }, [workspaceAuthorityKey])
  useEffect(() => {
    const capabilities = workspaceCapabilitiesQuery.data
    const nextAttachment = capabilities
      ? `${capabilities.repository_public_id}\u0000${capabilities.repository_attachment_public_id}`
      : null
    const previousAttachment = previousWorkspaceAttachmentRef.current
    if (previousAttachment !== null && nextAttachment !== null && previousAttachment !== nextAttachment) {
      setWorkspaceFilesTarget('')
      const previousAuthorityKey = previousWorkspaceMutationAuthorityKeyRef.current
      const dirtyBuffers = workspaceDocuments.dirtyBuffers(previousAuthorityKey)
      if (dirtyBuffers.length) {
        setWorkspaceDialog((current) => current ?? {
          authorityKey: previousAuthorityKey,
          input: currentEditorInput?.authorityKey === previousAuthorityKey
            ? currentEditorInput
            : null,
          kind: 'transition',
          paths: dirtyBuffers.map((buffer) => buffer.path),
        })
      }
    }
    previousWorkspaceAttachmentRef.current = nextAttachment
    previousWorkspaceMutationAuthorityKeyRef.current = workspaceMutationAuthorityKey
  }, [
    currentEditorInput,
    workspaceCapabilitiesQuery.data,
    workspaceDocuments,
    workspaceMutationAuthorityKey,
  ])
  useEffect(() => {
    const cursor = workspaceWatchCursorQuery.data
    const capabilities = workspaceCapabilitiesQuery.data
    if (
      !cursor
      || cursor.state !== 'reconciling'
      || !capabilities
      || cursor.repositoryPublicId !== capabilities.repository_public_id
      || cursor.repositoryAttachmentPublicId
        !== capabilities.repository_attachment_public_id
    ) return

    const cursorKey = QUERY_KEYS.projectWorkspace.watchCursor(scope)
    const sequence = ++workspaceReconcileSequenceRef.current
    const abort = new AbortController()
    const buffers = workspaceDocuments.listBuffers(workspaceMutationAuthorityKey)
    const stillCurrent = () => {
      const current = queryClient.getQueryData<ProjectWorkspaceWatchCursor>(cursorKey)
      return sequence === workspaceReconcileSequenceRef.current
        && current?.epoch === cursor.epoch
        && current.generation === cursor.generation
        && current.repositoryPublicId === cursor.repositoryPublicId
        && current.repositoryAttachmentPublicId === cursor.repositoryAttachmentPublicId
    }
    const assertAuthority = (result: {
      repository_attachment_public_id: string
      repository_public_id: string
    }) => {
      if (
        result.repository_public_id !== cursor.repositoryPublicId
        || result.repository_attachment_public_id !== cursor.repositoryAttachmentPublicId
      ) throw new Error('Workspace reconciliation authority changed.')
    }

    void (async () => {
      try {
        await queryClient.cancelQueries({
          queryKey: QUERY_KEYS.projectWorkspace.diffs(scope, workspaceMutationAuthorityKey),
        })
        await queryClient.cancelQueries({ queryKey: QUERY_KEYS.projectWorkspace.tree(scope), exact: true })
        const [nextCapabilities, nextTree, nextChanges, ...files] = await Promise.all([
          getProjectWorkspaceCapabilities(scope, abort.signal),
          getProjectWorkspaceTree(scope, abort.signal),
          getProjectWorkspaceChanges(scope, abort.signal),
          ...buffers.map((buffer) => getProjectWorkspaceFile(
            scope,
            buffer.path,
            abort.signal,
          )),
        ])
        for (const result of [nextCapabilities, nextTree, nextChanges, ...files]) {
          assertAuthority(result)
        }
        if (!stillCurrent()) return
        queryClient.setQueryData(
          QUERY_KEYS.projectWorkspace.capabilities(scope),
          nextCapabilities,
        )
        queryClient.setQueryData(QUERY_KEYS.projectWorkspace.tree(scope), nextTree)
        queryClient.setQueryData(QUERY_KEYS.projectWorkspace.changes(scope), nextChanges)
        files.forEach((file, index) => {
          const buffer = buffers[index]
          if (!buffer || !stillCurrent()) return
          queryClient.setQueryData(
            QUERY_KEYS.projectWorkspace.file(scope, buffer.path),
            file,
          )
          workspaceDocuments.seed(workspaceMutationAuthorityKey, file)
        })
        if (stillCurrent()) {
          queryClient.setQueryData(cursorKey, {
            ...cursor,
            reason: undefined,
            state: 'ready',
          })
        }
      } catch (error) {
        if (abort.signal.aborted || !stillCurrent()) return
        queryClient.setQueryData(cursorKey, {
          ...cursor,
          reason: 'reconciliation_failed',
          state: 'stale',
        })
      }
    })()

    return () => abort.abort()
  }, [
    queryClient,
    scope.organizationPublicId,
    scope.projectPublicId,
    scope.sessionHash,
    workspaceCapabilitiesQuery.data,
    workspaceDocuments,
    workspaceMutationAuthorityKey,
    workspaceWatchCursorQuery.data,
  ])
  const workspaceNavigationBlocker = useBlocker(({ currentLocation, nextLocation }) => (
    workspaceDocuments.hasDirty()
    && currentLocation.pathname !== nextLocation.pathname
  ))
  useEffect(() => {
    if (workspaceNavigationBlocker.state !== 'blocked') return
    const dirtyBuffers = workspaceDocuments.dirtyBuffers()
    const dirtyAuthorityKey = dirtyBuffers[0]?.authorityKey ?? workspaceMutationAuthorityKey
    setWorkspaceDialog((current) => current ?? {
      authorityKey: dirtyAuthorityKey,
      input: currentEditorInput?.authorityKey === dirtyAuthorityKey
        ? currentEditorInput
        : null,
      kind: 'transition',
      paths: dirtyBuffers
        .filter((buffer) => buffer.authorityKey === dirtyAuthorityKey)
        .map((buffer) => buffer.path),
    })
  }, [
    currentEditorInput,
    workspaceDocuments,
    workspaceMutationAuthorityKey,
    workspaceNavigationBlocker.state,
  ])
  const saveWorkspaceDocument = useCallback(async (
    path: string,
    expectedRevision?: string,
    expectedAuthorityKey?: string,
  ) => {
    const capabilities = workspaceCapabilitiesQuery.data
    if (
      !capabilities
      || capabilities.mutation.state !== 'available'
      || !capabilities.repository_public_id
      || !capabilities.repository_attachment_public_id
    ) return false

    const authorityKey = createWorkspaceAuthorityKey({
      organizationPublicId: scope.organizationPublicId,
      projectPublicId: scope.projectPublicId,
      repositoryAttachmentPublicId: capabilities.repository_attachment_public_id,
      repositoryPublicId: capabilities.repository_public_id,
      sessionHash: scope.sessionHash,
    })
    if (expectedAuthorityKey && expectedAuthorityKey !== authorityKey) return false
    let currentBuffer = workspaceDocuments.getBuffer(authorityKey, path)
    if (!currentBuffer) return false
    if (currentBuffer.saveRequest) {
      await new Promise<void>((resolve) => {
        const unsubscribe = workspaceDocuments.subscribe(() => {
          if (!workspaceDocuments.getBuffer(authorityKey, path)?.saveRequest) {
            unsubscribe()
            resolve()
          }
        })
      })
      if (workspaceMutationAuthorityKeyRef.current !== authorityKey) return false
      currentBuffer = workspaceDocuments.getBuffer(authorityKey, path)
      return Boolean(currentBuffer && !currentBuffer.dirty && !currentBuffer.saveRequest)
    }
    const request = workspaceDocuments.beginSave(authorityKey, path, expectedRevision)
    if (!request) return !currentBuffer.dirty

    let result: Awaited<ReturnType<typeof saveProjectWorkspaceFile>>
    try {
      result = await saveProjectWorkspaceFile(scope, {
        content: request.snapshot,
        expected_revision: request.expectedRevision,
        path,
        repository_attachment_public_id: capabilities.repository_attachment_public_id,
        repository_public_id: capabilities.repository_public_id,
      })
      if (workspaceMutationAuthorityKeyRef.current !== authorityKey) {
        throw new Error('The active repository attachment changed while the file was saving.')
      }
      if (
        result.repository_public_id !== capabilities.repository_public_id
        || result.repository_attachment_public_id
          !== capabilities.repository_attachment_public_id
        || typeof result.content !== 'string'
        || typeof result.revision !== 'string'
        || typeof result.size !== 'number'
      ) throw new Error('The save response did not match the active repository attachment.')
    } catch (error) {
      const shape = workspaceMutationErrorShape(error)
      let conflict = null
      if (shape.code === 'workspace_revision_conflict') {
        try {
          const fresh = await getProjectWorkspaceFile(scope, path)
          if (
            fresh.repository_public_id === capabilities.repository_public_id
            && fresh.repository_attachment_public_id
              === capabilities.repository_attachment_public_id
          ) conflict = fresh
        } catch {
          // Keep the original conflict actionable when the comparison read fails.
        }
      }
      workspaceDocuments.settleSaveError(
        authorityKey,
        path,
        request.id,
        shape,
        conflict,
      )
      void queryClient.invalidateQueries({
        queryKey: QUERY_KEYS.projectWorkspace.capabilities(scope),
      })
      return false
    }

    workspaceDocuments.settleSaveSuccess(authorityKey, path, request.id, {
      content: result.content,
      path,
      repository_attachment_public_id: result.repository_attachment_public_id,
      repository_public_id: result.repository_public_id,
      revision: result.revision,
      size: result.size,
    })
    queryClient.setQueryData(QUERY_KEYS.projectWorkspace.file(scope, path), result)
    await Promise.allSettled([
      queryClient.invalidateQueries({ queryKey: QUERY_KEYS.projectWorkspace.tree(scope) }),
      queryClient.invalidateQueries({ queryKey: QUERY_KEYS.projectWorkspace.changes(scope) }),
      queryClient.invalidateQueries({
        queryKey: QUERY_KEYS.projectWorkspace.diffs(scope, authorityKey),
      }),
      result.recovery_cleanup_required
        ? queryClient.invalidateQueries({
            queryKey: QUERY_KEYS.projectWorkspace.capabilities(scope),
          })
        : Promise.resolve(),
    ])
    return !workspaceDocuments.getBuffer(authorityKey, path)?.dirty
  }, [
    queryClient,
    scope,
    workspaceCapabilitiesQuery.data,
    workspaceDocuments,
  ])
  /** The explicit next-message Plan selection belongs only to the active child chat. */
  const draftScope = useMemo<ChatDraftScope>(() => ({ userId: account?.user.id,
    organizationPublicId: scope.organizationPublicId, projectPublicId: scope.projectPublicId,
    sessionHash: scope.sessionHash, conversationId: activeChatHash, surface: 'workbench' }),
  [account?.user.id, scope.organizationPublicId, scope.projectPublicId, scope.sessionHash, activeChatHash])
  const planSelectionStoreRef = useRef<ReturnType<typeof createComposerPlanSelectionStore> | null>(null)
  if (!planSelectionStoreRef.current) {
    planSelectionStoreRef.current = createComposerPlanSelectionStore()
  }
  const [planChatHash, setPlanChatHashState] = useState<string | null>(null)
  const setPlanChatHash = useCallback((chatHash: string | null) => {
    planSelectionStoreRef.current?.setChatHash(chatHash)
    setPlanChatHashState(chatHash)
  }, [])
  const changePlanChatHash = useCallback((chatHash: string | null) => {
    if (planSelectionStoreRef.current?.getChatHash() === chatHash) return
    bumpChatDraftRevision(draftScope)
    setPlanChatHash(chatHash)
  }, [draftScope, setPlanChatHash])
  const activeChatHashRef = useRef(activeChatHash)
  activeChatHashRef.current = activeChatHash
  const shareAsPlan = planChatHash === activeChatHash
  const [roomConnections, setRoomConnections] = useState<Record<string, PdoRoomConnection>>({})
  const handleRoomConnectionChange = useCallback((
    chatHash: string,
    connection: PdoRoomConnection | null,
  ) => {
    setRoomConnections((current) => {
      if (connection) {
        if (current[chatHash] === connection) return current
        return { ...current, [chatHash]: connection }
      }
      if (!(chatHash in current)) return current
      const next = { ...current }
      delete next[chatHash]
      return next
    })
  }, [])
  const unavailableApplySchedule = useCallback(() => {}, [])
  const unavailableReconnect = useCallback(() => {}, [])
  const activeRoomConnection = roomConnections[activeChatHash]
  const {
    applySchedule = unavailableApplySchedule,
    closeReason = null,
    connectionState = 'connecting',
    messages: incomingRoomMessages = [],
    reconnect = unavailableReconnect,
    schedules = [],
  } = activeRoomConnection ?? {}
  const roomLive = connectionState === 'open' && !closeReason
  const groupChat = activeRoomConnection?.groupChat?.ownerKey === viewKey ? activeRoomConnection.groupChat : null
  const sharedThreadReady = roomLive && !!groupChat && !groupChat.unavailable && groupChat.members.length > 0
  useEffect(() => {
    if (closeReason?.kind === 'auth_rejected' || closeReason?.kind === 'scope_not_found') {
      viewActions.forgetThread()
    } else if (sharedThreadReady) {
      viewActions.rememberThread()
    }
  }, [closeReason?.kind, sharedThreadReady, viewActions])
  const readOnlyChat = groupChat?.canPost === false
  const roomMessages = useMemo(() => incomingRoomMessages.map(message => displayRoomMessage(message, groupChat)),
    [incomingRoomMessages, groupChat])
  const inspection = activeRoomConnection?.inspectionOwnerKey === viewKey ? activeRoomConnection.inspections : null
  const resultEntries = useMemo(() => Object.values(inspection?.results ?? {}), [inspection?.results])
  const selectedResult = view.selectedResultKey ? inspection?.results[view.selectedResultKey] : undefined
  const selectedPath = currentEditorInput?.kind === 'file' ? currentEditorInput.path : ''
  // Observe the existing editor query. Selecting a result never starts a file read on its own.
  const loadedFile = useQuery({ queryKey: QUERY_KEYS.projectWorkspace.file(scope, selectedPath),
    queryFn: () => getProjectWorkspaceFile(scope, selectedPath), enabled: false }).data
  const boundFile = selectedPath && loadedFile?.path === selectedPath
    && loadedFile.repository_public_id === currentEditorInput?.repositoryPublicId
    && loadedFile.repository_attachment_public_id === currentEditorInput?.repositoryAttachmentPublicId
    && loadedFile.repository_public_id === workspaceCapabilitiesQuery.data?.repository_public_id
    && loadedFile.repository_attachment_public_id === workspaceCapabilitiesQuery.data?.repository_attachment_public_id ? loadedFile : null
  const definitions = useQuery({ queryKey: QUERY_KEYS.agentDefinitions.list(scope.organizationPublicId, scope.projectPublicId),
    queryFn: () => listAgentDefinitions(scope.organizationPublicId, scope.projectPublicId),
    enabled: !!inspection?.capability?.request_supported, staleTime: 60_000 })
  const roomInvocations = useQuery({ queryKey: roomInvocationOptionsQueryKey(scope), queryFn: () => getRoomInvocationOptions(scope),
    enabled: !!inspection?.capability?.request_supported, refetchOnWindowFocus: false })
  const agents = (definitions.data?.items ?? []).filter(agent => agent.lifecycle_state === 'published'
    && roomInvocations.data?.runtime_sessions.some(runtime => runtime.actor_id === agent.public_id
      && runtime.repository_id === workspaceCapabilitiesQuery.data?.repository_public_id && ['online','launching','reconnecting'].includes(runtime.status)))
  const [inspectionAgent, setInspectionAgent] = useState('')
  const recipient = agents.find(agent => agent.public_id === inspectionAgent) ?? (agents.length === 1 ? agents[0] : null)
  const labelFor = (id: string) => definitions.data?.items.find(def => def.public_id === id)?.label
  const attentionSeen = useRef({ key: viewKey, sequences: new Map<string, number>() })
  useEffect(() => {
    if (attentionSeen.current.key !== viewKey) attentionSeen.current = { key: viewKey, sequences: new Map() }
    const visibleKeys = new Set(resultEntries.map(entry => workbenchResultKey(entry.event)))
    for (const key of attentionSeen.current.sequences.keys()) if (!visibleKeys.has(key)) attentionSeen.current.sequences.delete(key)
    let next = view
    for (const entry of resultEntries) {
      const key = workbenchResultKey(entry.event)
      const acceptedSequence = attentionSeen.current.sequences.get(key) ?? 0
      if (entry.event.sequence <= acceptedSequence || entry.conflict) continue
      attentionSeen.current.sequences.set(key, entry.event.sequence)
      next = reduceResultAttention(next, entry.event, { scope: viewScope, dirty: workspaceDocuments.hasDirty(),
        visible: !workHidden && !workspaceHidden && !isDockFullscreen && !document.hidden, replay: entry.replay, acceptedSequence })
    }
    if (next !== view) updateView(next)
  }, [isDockFullscreen, resultEntries, updateView, view, viewKey, viewScope, workHidden, workspaceDocuments, workspaceHidden])
  const chatMessages = useMemo(
    () => roomMessages.map(message => toWorkbenchMessage(message, groupChat?.selfKey)),
    [roomMessages, groupChat?.selfKey]
  )
  const messageParents = useMemo(() => new Map(roomMessages.map(message => [message.id, message])), [roomMessages])
  const threadPreview = activeChat?.isMain && activeRoomConnection?.inspectionOwnerKey === viewKey
    ? roomMessages.filter(message => message.sender !== 'system' && message.text.trim()
      && ['chat', 'message', 'plan'].includes(message.type ?? 'chat')).at(-1) : undefined
  const { draft: composerText, setDraft: setComposerText, replyTarget, setReplyTarget } = useChatDraft(draftScope)
  const [composerError, setComposerError] = useState<string | null>(null)
  const [oneShotNotice, setOneShotNotice] = useState<string | null>(null)
  const composerOwnerRef = useRef(viewKey)
  composerOwnerRef.current = viewKey
  const composerMountedRef = useRef(true)
  useEffect(() => { composerMountedRef.current = true; return () => { composerMountedRef.current = false } }, [])
  const composerAttemptsRef = useRef(new WeakMap<Event, CapturedComposerAttempt>())
  const planReservationsRef = useRef(new Map<string, { reservation: ComposerPlanReservation; draftScope: ChatDraftScope; revision: number }>())
  const composerTextareaRef = useRef<HTMLTextAreaElement | null>(null)
  useEffect(() => {
    setComposerError(null)
    setOneShotNotice(null)
  }, [viewKey])
  useEffect(() => {
    for (const connection of Object.values(roomConnections)) for (const entry of connection.submissionStates) {
      const captured = planReservationsRef.current.get(entry.request.submission_id)
      if (!captured || (entry.state !== 'failed' && entry.state !== 'confirmed')) continue
      if (entry.state === 'confirmed') planReservationsRef.current.delete(entry.request.submission_id)
      if (entry.state === 'failed' && !entry.statusRequest && workbenchViewKey(entry.scope) === composerOwnerRef.current
        && getDraftSnapshot(captured.draftScope).revision === captured.revision
        && planSelectionStoreRef.current?.restore(captured.reservation, activeChatHashRef.current)) {
        setPlanChatHashState(captured.reservation.chatHash)
      }
    }
  }, [roomConnections])
  const [selectedMicId, setSelectedMicId] = useState<string | undefined>()
  const [voiceInputState, setVoiceInputState] = useState<SpeechInputState>({
    mode: 'none',
    phase: 'idle',
  })
  const [voiceError, setVoiceError] = useState<string | null>(null)
  const [voiceModeOpen, setVoiceModeOpen] = useState(false)
  const isVoiceInputBusy = voiceInputState.phase === 'recording' || voiceInputState.phase === 'processing'
  const showVoicePanel = voiceModeOpen || isVoiceInputBusy || Boolean(voiceError)
  const voiceStatusQuery = useQuery({
    queryKey: QUERY_KEYS.workbench.voiceStatus('pdo.chat'),
    queryFn: () => getVoiceStatus('pdo.chat'),
    staleTime: 30_000,
  })
  const voiceStatus = voiceStatusQuery.data
  const voiceStatusError = voiceStatusQuery.error instanceof Error
    ? voiceStatusQuery.error.message
    : voiceStatusQuery.error
      ? 'Voice status is unavailable.'
      : null
  const sttStatus = voiceStatus?.capabilities.stt
  const sttUnavailableReason = voiceStatusError ?? sttStatus?.reason ?? null
  const isSttAvailable = Boolean(sttStatus?.available)
  const voiceInputDisabled = voiceStatusQuery.isLoading || !isSttAvailable
  const [useWebSearch, setUseWebSearch] = useState(false)
  useEffect(() => {
    setPlanChatHash(null)
  }, [activeChatHash, scope.organizationPublicId, scope.projectPublicId, scope.sessionHash])
  useEffect(() => {
    setEditorInput(null)
    setWorkspaceFilesTarget('')
  }, [workspaceAuthorityKey])
  useEffect(() => {
    if (routeDockFeature) {
      updateView({ destination: routeDockFeature === 'image' ? 'image' : dockTabForFeature(routeDockFeature) as WorkDestination, focus: 'work' })
    }
  }, [routeDockFeature, updateView])
  useEffect(() => {
    if (!isDockFullscreen) return
    const closeOnEscape = (event: globalThis.KeyboardEvent) => {
      if (event.key !== 'Escape' || event.defaultPrevented) return
      const fullscreenDock = document.querySelector<HTMLElement>(
        '[data-dock-presentation="fullscreen"]',
      )
      if (!fullscreenDock?.contains(document.activeElement)) return
      event.preventDefault()
      closeDockFullscreen()
    }
    document.addEventListener('keydown', closeOnEscape)
    return () => document.removeEventListener('keydown', closeOnEscape)
  }, [closeDockFullscreen, isDockFullscreen])
  useEffect(() => {
    const wasFullscreen = wasDockFullscreenRef.current
    wasDockFullscreenRef.current = isDockFullscreen
    if (!wasFullscreen || isDockFullscreen) return
    const frame = window.requestAnimationFrame(() => expandDockButtonRef.current?.focus())
    return () => window.cancelAnimationFrame(frame)
  }, [isDockFullscreen])
  useEffect(() => {
    void ensureFontFacePackagesLoaded([COMPOSER_INPUT_FONT_FACE_ID])
  }, [])


  const openDockTab = useCallback((tab: DockTabId) => {
    selectDestination(tab === 'imageViewer' ? 'image' : tab)
    if (isDockFullscreen) navigate(routeWithSearchParams(projectSessionActivityRoute({ ...scope, activity: dockSlugForTab(tab) }), searchWithoutPresentation(searchParams)))
  }, [isDockFullscreen, navigate, scope, searchParams, selectDestination])
  const openAuxiliaryTab = useCallback((tab: AuxiliaryTabId) => {
    setActiveAuxiliaryTab(tab)
    selectDestination('files')
  }, [selectDestination])
  const handleAuxiliaryTabChange = useCallback((value: string) => openAuxiliaryTab(value as AuxiliaryTabId), [openAuxiliaryTab])

  const openWorkspaceEditor = useCallback((resource: OpenWorkspaceResource) => {
    const input = createWorkspaceEditorInput({
      authorityKey: workspaceAuthorityKey,
      organizationPublicId: scope.organizationPublicId,
      projectPublicId: scope.projectPublicId,
      resource,
      sessionHash: scope.sessionHash,
    })
    if (!input.path) return

    setEditorInput(input)
    selectDestination('files')
  }, [
    selectDestination,
    scope.organizationPublicId,
    scope.projectPublicId,
    scope.sessionHash,
    workspaceAuthorityKey,
  ])

  const focusSelectedWorkspaceRow = useCallback(() => {
    const selectedRow = workbenchGridRef.current?.querySelector<HTMLElement>(
      '[data-testid="workspace-file-list"] [aria-selected="true"], [data-testid="workspace-tree"] [aria-selected="true"]',
    )
    const activeResourceTab = workbenchGridRef.current?.querySelector<HTMLElement>(
      '[aria-label="Changes and Files"] [role="tab"][data-active]',
    )
    const focusTarget = selectedRow ?? activeResourceTab
    focusTarget?.focus()
  }, [])

  const finishWorkspaceEditorClose = useCallback((
    input: WorkspaceEditorInput,
    discard: boolean,
  ) => {
    if (input.kind === 'file') {
      if (discard) workspaceDocuments.discard(input.authorityKey, input.path)
      workspaceDocuments.disposeDocument(input.authorityKey, input.path, discard)
    }
    setEditorInput(null)
    window.requestAnimationFrame(focusSelectedWorkspaceRow)
  }, [focusSelectedWorkspaceRow, workspaceDocuments])

  const requestCloseWorkspaceEditor = useCallback(() => {
    const input = currentEditorInput
    if (!input) return
    const buffer = input.kind === 'file'
      ? workspaceDocuments.getBuffer(input.authorityKey, input.path)
      : null
    if (buffer?.dirty) {
      setWorkspaceDialog({
        authorityKey: input.authorityKey,
        input,
        kind: 'close',
        paths: [input.path],
      })
      return
    }
    finishWorkspaceEditorClose(input, false)
  }, [currentEditorInput, finishWorkspaceEditorClose, workspaceDocuments])

  const focusWorkspaceBuffer = useCallback((path: string) => {
    const capabilities = workspaceCapabilitiesQuery.data
    if (!capabilities) return
    openWorkspaceEditor({
      kind: 'file',
      path,
      repositoryAttachmentPublicId: capabilities.repository_attachment_public_id,
      repositoryPublicId: capabilities.repository_public_id,
    })
    setActiveAuxiliaryTab('files')
    selectDestination('files')
  }, [openWorkspaceEditor, selectDestination, workspaceCapabilitiesQuery.data])

  const currentInspection = useRef(inspection)
  currentInspection.current = inspection
  const [openResultNotice, setOpenResultNotice] = useState<string | null>(null)
  useEffect(() => {
    setOpenResultNotice(null)
    return () => resultReader.current?.abort()
  }, [viewKey, workspaceMutationAuthorityKey, workspaceHidden, view.destination, view.selectedResultKey])
  const activityHeading = useRef<HTMLHeadingElement>(null)
  const activityTrigger = useRef<HTMLElement | null>(null)
  const requestedActivityFocus = useRef<'heading' | 'return' | null>(null)
  useEffect(() => {
    const request = requestedActivityFocus.current
    if (!request || (request === 'heading' ? workHidden || view.destination !== 'activity' : conversationHidden)) return
    const frame = window.requestAnimationFrame(() => {
      if (request === 'heading') activityHeading.current?.focus()
      else {
        const trigger = activityTrigger.current
        const target = trigger?.isConnected && !trigger.closest('[inert],[hidden]') ? trigger : composerTextareaRef.current
        target?.focus()
        activityTrigger.current = null
      }
      requestedActivityFocus.current = null
    })
    return () => window.cancelAnimationFrame(frame)
  }, [view, conversationHidden, workHidden])
  const closeToolActivity = () => {
    requestedActivityFocus.current = 'return'
    selectDestination('none')
  }
  const selectToolResult = (event: WorkbenchResultEvent) => {
    if (!sameResultOrigin(event, viewScope)) return
    const trigger = document.activeElement
    if (trigger instanceof HTMLElement && !trigger.closest('[data-testid="adjacent-tool-work"]')) activityTrigger.current = trigger
    requestedActivityFocus.current = 'heading'
    resultReader.current?.abort()
    updateView({ selectedResultKey: workbenchResultKey(event), destination: 'activity', focus: 'work',
      pinnedResultKey: view.pinnedResultKey === workbenchResultKey(event) ? view.pinnedResultKey : null,
      pendingResultKeys: view.pendingResultKeys.filter(key => key !== workbenchResultKey(event)) })
  }
  const openToolResult = useCallback(async (event: WorkbenchResultEvent, confirmedClose = false) => {
    resultReader.current?.abort()
    const key = workbenchResultKey(event)
    const ref = event.resource
    const belongs = () => currentInspection.current?.ownerKey === viewKey
      && currentInspection.current?.results[key]?.event.eventId === event.eventId && !currentInspection.current?.results[key]?.conflict
    if (!ref || !sameResultOrigin(event, viewScope) || !belongs()) return
    if (!confirmedClose && currentEditorInput && workspaceDocuments.getBuffer(currentEditorInput.authorityKey, currentEditorInput.path)?.dirty) {
      setWorkspaceDialog({ authorityKey: currentEditorInput.authorityKey, input: currentEditorInput, kind: 'close', paths: [currentEditorInput.path], openResultKey: key })
      return
    }
    const reader = new AbortController()
    resultReader.current = reader
    const current = () => !reader.signal.aborted && belongs() && resultReader.current === reader
    setOpenResultNotice(null)
    try {
      const caps = await getProjectWorkspaceCapabilities(scope, reader.signal)
      if (!current()) return
      if (caps.repository_public_id !== ref.repositoryPublicId || caps.repository_attachment_public_id !== ref.repositoryAttachmentPublicId) {
        setOpenResultNotice('This file is no longer attached to the current workspace.'); return
      }
      const file = await getProjectWorkspaceFile(scope, ref.path, reader.signal)
      if (!current()) return
      if (!fileMatchesReference(ref, file)) { setOpenResultNotice('The file has changed since this inspection.'); return }
      if (currentEditorInput && workspaceDocuments.getBuffer(currentEditorInput.authorityKey, currentEditorInput.path)?.dirty) {
        setWorkspaceDialog({ authorityKey: currentEditorInput.authorityKey, input: currentEditorInput, kind: 'close', paths: [currentEditorInput.path], openResultKey: key })
        return
      }
      queryClient.setQueryData(QUERY_KEYS.projectWorkspace.file(scope, ref.path), file)
      updateView({ selectedResultKey: key })
      setActiveAuxiliaryTab('files')
      openWorkspaceEditor({ kind: 'file', path: ref.path, repositoryPublicId: ref.repositoryPublicId, repositoryAttachmentPublicId: ref.repositoryAttachmentPublicId })
    } catch (error) {
      if (!current()) return
      const status = error instanceof PdoApiError ? error.status : 0
      setOpenResultNotice(status === 401 || status === 403 ? 'Access to this file was denied.'
        : status === 404 ? 'This file is unavailable.' : status === 409 ? 'The workspace requires recovery before opening this file.'
        : 'Could not open the result. Try Open file again.')
    }
  }, [currentEditorInput, openWorkspaceEditor, queryClient, scope, updateView, viewKey, viewScope, workspaceDocuments])

  const resumeResultAfterClose = useCallback((key?: string) => {
    const result = key ? currentInspection.current?.results[key] : null
    if (result && !result.conflict) void openToolResult(result.event, true)
  }, [openToolResult])

  const cancelWorkspaceDialog = useCallback(() => {
    if (workspaceDialog?.kind === 'transition' && workspaceNavigationBlocker.state === 'blocked') {
      workspaceNavigationBlocker.reset()
    }
    setWorkspaceDialog(null)
  }, [workspaceDialog?.kind, workspaceNavigationBlocker])

  const discardWorkspaceDialog = useCallback(() => {
    const request = workspaceDialog
    if (!request) return
    if (request.kind === 'close' && request.input) {
      finishWorkspaceEditorClose(request.input, true)
      setWorkspaceDialog(null)
      resumeResultAfterClose(request.openResultKey)
      return
    }
    workspaceDocuments.discardAll(request.authorityKey)
    workspaceDocuments.dispose(request.authorityKey)
    setWorkspaceDialog(null)
    if (workspaceNavigationBlocker.state === 'blocked') workspaceNavigationBlocker.proceed()
  }, [
    finishWorkspaceEditorClose,
    resumeResultAfterClose,
    workspaceDialog,
    workspaceDocuments,
    workspaceNavigationBlocker,
  ])

  const saveWorkspaceDialog = useCallback(async () => {
    const request = workspaceDialog
    if (!request) return { ok: false }
    if (request.kind === 'close' && request.input) {
      const ok = await saveWorkspaceDocument(
        request.input.path,
        undefined,
        request.input.authorityKey,
      )
      if (!ok) return { failingPath: request.input.path, ok: false }
      finishWorkspaceEditorClose(request.input, false)
      setWorkspaceDialog(null)
      resumeResultAfterClose(request.openResultKey)
      return { ok: true }
    }
    const result = await workspaceDocuments.saveAll(
      request.authorityKey,
      (buffer: WorkspaceDocumentBuffer) => saveWorkspaceDocument(
        buffer.path,
        undefined,
        buffer.authorityKey,
      ),
    )
    if (!result.ok) {
      if (result.failingPath) focusWorkspaceBuffer(result.failingPath)
      return result
    }
    workspaceDocuments.dispose(request.authorityKey)
    setWorkspaceDialog(null)
    if (workspaceNavigationBlocker.state === 'blocked') workspaceNavigationBlocker.proceed()
    return result
  }, [
    finishWorkspaceEditorClose,
    focusWorkspaceBuffer,
    resumeResultAfterClose,
    saveWorkspaceDocument,
    workspaceDialog,
    workspaceDocuments,
    workspaceNavigationBlocker,
  ])

  const handleNewSession = useCallback(() => {
    setPlanChatHash(null)
    createSession.mutate(
      { organizationPublicId: scope.organizationPublicId, projectPublicId: scope.projectPublicId },
      { onError: (error) => notify.error(error.message) },
    )
  }, [createSession, scope.organizationPublicId, scope.projectPublicId])

  const retryComposerSubmission = useCallback((id: string) => {
    const captured = planReservationsRef.current.get(id)
    if (captured && getDraftSnapshot(captured.draftScope).revision === captured.revision
      && planSelectionStoreRef.current?.getChatHash() === activeChatHash) {
      const reservation = planSelectionStoreRef.current.reserve(activeChatHash)
      if (reservation) {
        planReservationsRef.current.set(id, { ...captured, reservation })
        setPlanChatHashState(null)
      }
    }
    if (!activeRoomConnection?.retryOrdinarySubmission(id)) {
      const pending = planReservationsRef.current.get(id)
      if (pending && getDraftSnapshot(pending.draftScope).revision === pending.revision
        && planSelectionStoreRef.current?.restore(pending.reservation, activeChatHash)) {
        setPlanChatHashState(activeChatHash)
      }
    }
  }, [activeRoomConnection, activeChatHash])

  const captureComposerSubmit = useCallback((event: FormEvent<HTMLFormElement>) => {
    if (activeRoomConnection?.groupChat?.canPost === false) {
      event.preventDefault()
      event.stopPropagation()
      return
    }
    const submitter = (event.nativeEvent as SubmitEvent).submitter
    const actionValue = submitter instanceof HTMLButtonElement ? submitter.value : ''
    composerAttemptsRef.current.set(event.nativeEvent, {
      scope: { ...viewScope }, draftScope: { ...draftScope }, snapshot: getDraftSnapshot(draftScope),
      connection: activeRoomConnection ?? null,
      lifetime: activeRoomConnection?.captureLegacyAction(viewScope) ?? null,
      action: actionValue === 'attachment' ? 'attachment' : actionValue === 'command' ? 'command' : 'ordinary',
      planChatHash, replyTo: getChatReplyTarget(draftScope)?.messageId ?? null,
    })
  }, [viewScope, draftScope, activeRoomConnection, planChatHash])

  const handleComposerSubmit = useCallback(async (message: PromptInputMessage, event: FormEvent<HTMLFormElement>) => {
    // PromptInput converts blobs asynchronously before calling this callback.
    // This event's ownership was frozen in the capture phase, before that await.
    const attempt = composerAttemptsRef.current.get(event.nativeEvent)
    composerAttemptsRef.current.delete(event.nativeEvent)
    const current = () => Boolean(attempt && composerMountedRef.current
      && composerOwnerRef.current === workbenchViewKey(attempt.scope)
      && attempt.lifetime && attempt.connection?.captureLegacyAction(attempt.scope) === attempt.lifetime)
    if (!attempt || !current()) throw new Error('The chat changed before sending. Your draft is kept.')
    if (message.text !== attempt.snapshot.text) throw new Error('The draft changed before sending. Please try again.')
    if (!message.text.trim() && !message.files.length) return
    setComposerError(null)
    setOneShotNotice(null)
    const attachmentText = attempt.action === 'attachment' && message.files.length
      ? `Sent ${message.files.length} attachment${message.files.length === 1 ? '' : 's'}` : ''
    const text = message.text.trim() || attachmentText
    let reservation: ComposerPlanReservation | null = null
    try {
      const existing = getSubmissionForRevision(attempt.scope, attempt.snapshot.revision)
      const msgType = existing?.request.msg_type ?? (attempt.planChatHash === attempt.scope.chatHash ? 'plan' : 'chat')
      if (!existing && msgType === 'plan' && getDraftSnapshot(attempt.draftScope).revision === attempt.snapshot.revision
        && planSelectionStoreRef.current?.getChatHash() === attempt.planChatHash) {
        reservation = planSelectionStoreRef.current.reserve(attempt.scope.chatHash)
        if (reservation) setPlanChatHashState(null)
      }
      if (attempt.action === 'ordinary') {
        if (message.files.length) throw new Error('Choose Send files once to send these attachments.')
        if (isOneShotCommand(text)) throw new Error('Choose Run command once for this action.')
        const result = attempt.connection!.submitOrdinaryMessage({
          text, msgType, replyTo: attempt.replyTo, attachments: [], draftRevision: attempt.snapshot.revision,
        })
        if (!('submissionId' in result)) throw new Error(result.code === 'message.draft_revision_conflict'
          ? 'This draft already has a different pending send. Edit it before sending again.'
          : 'Sending is unavailable in this chat. Your draft is kept.')
        if (result.created && reservation) planReservationsRef.current.set(result.submissionId,
          { reservation, draftScope: attempt.draftScope, revision: attempt.snapshot.revision })
        return
      }
      if (attempt.replyTo !== null) throw new Error('Clear the reply target before sending files or running a command.')
      if (/(?:^|[^\p{L}\p{N}_.%+@-])@[\p{L}\p{N}_-]+(?![\p{L}\p{N}_@-]|\.\w)/u.test(text)) {
        throw new Error('Send agent mentions separately from files and commands. Your draft is kept.')
      }
      const envelope = (attachments: Awaited<ReturnType<typeof uploadComposerFiles>>) => createComposerRoomMessageEnvelope({
        activeChatHash: attempt.scope.chatHash, attachments, planChatHash: attempt.planChatHash, text,
      }).input
      const result = attempt.action === 'attachment'
        ? await sendComposerAttachmentsOnce(() => current() ? attempt.lifetime : null,
          () => uploadComposerFiles(message.files, current),
          (lifetime, attachments) => attempt.connection!.sendLegacyActionOnce({ kind: 'attachment',
            input: envelope(attachments), expectedOrigin: attempt.scope, lifetime }))
        : attempt.connection!.sendLegacyActionOnce({ kind: 'command', input: envelope([]),
          expectedOrigin: attempt.scope, lifetime: attempt.lifetime })
      if (!result.sent && result.outcome !== 'unknown') throw new Error('The chat changed before sending. Your draft is kept.')
      if (current()) setOneShotNotice(`${result.sent ? 'Sent' : 'Attempted'} once. The outcome is unconfirmed; check the conversation before repeating.`)
      // Upload/transport success is not an authoritative message receipt.
    } catch (error) {
      if (current()) {
        setComposerError(error instanceof Error ? error.message : 'Sending is unavailable. Your draft is kept.')
        if (getDraftSnapshot(attempt.draftScope).revision === attempt.snapshot.revision
          && planSelectionStoreRef.current?.restore(reservation, activeChatHashRef.current)) {
          setPlanChatHashState(reservation?.chatHash ?? null)
        }
      }
      throw error
    }
  }, [])

  const handleComposerTextChange = useCallback(
    (event: React.ChangeEvent<HTMLTextAreaElement>) => {
      setComposerText(event.currentTarget.value)
    },
    [setComposerText]
  )

  const insertComposerText = useCallback((text: string) => {
    const insertion = text.trim()
    if (!insertion) return
    const current = composerTextareaRef.current?.value ?? composerText
    const separator = current && !/\s$/.test(current) ? ' ' : ''
    const next = `${current}${separator}${insertion} `
    if (composerTextareaRef.current) {
      composerTextareaRef.current.value = next
      composerTextareaRef.current.focus()
      composerTextareaRef.current.setSelectionRange(next.length, next.length)
    }
    setComposerText(next)
  }, [composerText, setComposerText])

  const handleTranscriptionChange = useCallback((transcript: string) => {
    const trimmed = transcript.trim()
    if (!trimmed) {
      return
    }
    setVoiceError(null)
    const current = composerTextareaRef.current?.value ?? composerText
    const next = current ? `${current.trimEnd()} ${trimmed}` : trimmed
    if (composerTextareaRef.current) {
      composerTextareaRef.current.value = next
    }
    setComposerText(next)
  }, [composerText, setComposerText])

  const transcribeAudioBlob = useCallback(async (audioBlob: Blob): Promise<string> => {
    if (!isSttAvailable) {
      setVoiceError(sttUnavailableReason ?? 'Voice transcription is disabled.')
      return ''
    }
    setVoiceError(null)
    try {
      const response = await transcribeVoiceSample({
        audio_base64: await blobToBase64(audioBlob),
        mime_type: audioBlob.type || 'audio/webm',
        session_hash: scope.sessionHash,
        organization_public_id: scope.organizationPublicId,
        project_public_id: scope.projectPublicId,
      })
      const transcript = response.transcript.trim()
      if (!transcript) {
        const recorded = audioBlob.size ? ` Recorded ${formatAudioSize(audioBlob.size)}.` : ''
        setVoiceError(`No transcript came back.${recorded} Try speaking closer to the mic or check voice policy.`)
        return ''
      }
      handleTranscriptionChange(transcript)
      return ''
    } catch (exc) {
      setVoiceError(exc instanceof Error ? exc.message : 'Voice transcription failed.')
      return ''
    }
  }, [
    handleTranscriptionChange,
    isSttAvailable,
    scope.organizationPublicId,
    scope.projectPublicId,
    scope.sessionHash,
    sttUnavailableReason,
  ])

  const toggleWebSearch = useCallback(() => {
    setUseWebSearch((current) => !current)
  }, [])

  const connectionNotice = closeReason?.kind === 'auth_rejected'
    ? {
        action: 'Refreshing session credentials...',
        detail: closeReason.reason,
        title: 'Reconnecting chat',
      }
    : closeReason?.kind === 'scope_not_found'
      ? {
          action: 'Open a saved chat from Recent, or start a new chat explicitly.',
          detail: closeReason.reason,
          title: 'This chat could not be opened',
        }
      : closeReason?.kind === 'transport_closed'
        ? {
            action: 'Select Reconnect to try again.',
            detail: closeReason?.reason ?? '',
            title: 'Chat connection closed',
          }
        : null

  const handleOpenRecentChats = useCallback(() => {
    navigate(projectRecentRoute(scope))
  }, [navigate, scope])

  const auxiliaryTabNavigation = (
    <div className="flex h-full w-full min-w-0 items-center justify-between gap-2">
      <AuxiliaryTabStrip onTabClick={openAuxiliaryTab} />
    </div>
  )
  const threadHref = activeChatHash ? projectSessionChatRoute({ ...scope, chatHash: activeChatHash }) : location.pathname
  const visibleCanvas = view.destination === 'canvas' ? view.canvases.find((canvas) => canvas.id === view.activeCanvasId) : undefined
  const standardDockTabs: Array<{ id: string; label: string }> = [
    { id: 'projectFiles', label: 'Files' }, { id: 'browser', label: 'Browser' }, { id: 'activity', label: 'Activity' },
  ]
  const extraDockLabels: Partial<Record<WorkDestination, string>> = {
    files: 'Working folder', agents: 'Members', image: 'Images',
    tasker: 'Tasker', notes: 'Notes', terminal: 'Terminal', reactFlow: 'Flow', jsonEditor: 'JSON',
  }
  const dockTabs = [...standardDockTabs, ...view.canvases.map((canvas) => ({ id: canvas.id, label: `Canvas ${canvas.number}` }))]
  const extraDockLabel = extraDockLabels[view.destination]
  if (extraDockLabel) dockTabs.push({ id: view.destination, label: extraDockLabel })
  function focusSharedThread(member?: GroupParticipant) {
    if (readOnlyChat) return
    if (threadsUseDrawer && threadsVisible) closeThreads()
    if (member?.kind === 'agent' && member.state === 'available' && member.mention) {
      const handle = '@' + member.mention
      if (!composerText.toLowerCase().split(/\s+/).includes(handle.toLowerCase())) insertComposerText(handle)
    } else if (member?.kind === 'person') {
      const prefix = member.label + ', '
      if (!/[@/]/.test(member.label) && !composerText.startsWith(prefix)) setComposerText(prefix + composerText)
    }
    setOneShotNotice(member ? 'Draft ready in this shared thread. Everyone in the project can read it.' : null)
    requestAnimationFrame(() => {
      if (composerOwnerRef.current === viewKey) composerTextareaRef.current?.focus()
    })
  }
  function unavailableCall() {
    if (threadsUseDrawer && threadsVisible) closeThreads()
    setOneShotNotice('Calling isn’t available yet.')
  }
  const threadList = (
    <ChatHistoryPanel key={`${scope.organizationPublicId}/${scope.projectPublicId}`}
      team={groupChat && (groupChat.unavailable
        ? <p role="status" className="p-3 text-xs text-muted-foreground">Team unavailable. Reconnect to retry.</p>
        : <ThreadParticipants members={groupChat.members} selfKey={groupChat.selfKey}
            onCall={unavailableCall} onText={focusSharedThread} readOnly={readOnlyChat} />)}
      organizationPublicId={scope.organizationPublicId} projectPublicId={scope.projectPublicId} sessionHash={scope.sessionHash}
      projectName={account?.project?.project_id === scope.projectPublicId ? account.project.name : undefined}
      currentTitle={conversationTitle.data?.title}
      currentPreview={threadPreview ? `${threadPreview.sender}: ${threadPreview.text}` : undefined}
      focusOnOpen={focusThreadSearch || threadsRequested} onClose={closeThreads} onSelect={selectThread} returnThread={threadHref} />
  )
  const layoutButton = viewKey && !workspaceHidden && !isDockFullscreen ? (
    <IconTooltip label={hasWork ? 'Hide side panel' : 'Show side panel'}>
      <Button ref={workDockToggle} className="pdo-side-panel-toggle"
        aria-label={hasWork ? 'Hide side panel' : 'Show side panel'}
        aria-expanded={hasWork}
        aria-controls={hasWork ? THREAD_WORK_DOCK_ID : undefined}
        type="button" variant="ghost" size="icon-sm" onClick={toggleWorkDock}>
        <PanelRight aria-hidden="true" />
      </Button>
    </IconTooltip>
  ) : null
  function renderDock(children: ReactNode) {
    if (isDockFullscreen) return (
      <aside aria-label="Session work" className="fixed inset-0 z-[100] bg-background">
        {children}
      </aside>
    )
    return (
      <ThreadWorkDock
        activeTab={visibleCanvas?.id ?? view.destination}
        activeCanvas={visibleCanvas}
        tabs={dockTabs}
        drawer={dockIsDrawer}
        width={effectiveDockWidth}
        canWiden={view.dockRestorePercent !== null || dockGeometry.maxPercent > dockGeometry.percent + 0.5}
        widened={view.dockRestorePercent !== null}
        buttonRef={workDockToggle}
        dragCue={activeDockDrag?.belowMinimum ? (activeDockDrag.armed ? 'Release to hide' : 'Drag farther to hide') : null}
        onSelect={selectWorkTab}
        onAddCanvas={addWorkCanvas}
        onCloseCanvas={closeWorkCanvas}
        onClose={closeWorkDock}
        onFullscreen={view.destination === 'browser' || view.destination === 'image' ? expandDock : undefined}
        onOpenWindow={view.destination === 'browser' || view.destination === 'image' ? openDockWindow : undefined}
        dockOptionsRef={expandDockButtonRef}
        onWiden={() => view.dockRestorePercent === null
          ? updateView({ dockRestorePercent: view.dockPercent, dockPercent: THREAD_DOCK_MAX_PERCENT })
          : updateView({ dockPercent: view.dockRestorePercent, dockRestorePercent: null })}
      >
        {children}
      </ThreadWorkDock>
    )
  }

  return (
    <TooltipProvider delayDuration={150}>
      {chatTabs.map((chat) => (
        <SessionChatRoomConnection
          accountId={account?.user.id}
          active={chat.chatHash === activeChatHash}
          chatHash={chat.chatHash}
          key={chat.chatHash}
          onConnectionChange={handleRoomConnectionChange}
          repositoryAttachmentPublicId={
            workspaceCapabilitiesQuery.data?.repository_attachment_public_id
          }
          repositoryPublicId={workspaceCapabilitiesQuery.data?.repository_public_id}
          scope={scope}
        />
      ))}
      <AppShell compactThreadsRail={!isDockFullscreen && !workspaceHidden} headerAction={layoutButton}
        hideRail={isDockFullscreen} stageVariant="workbench-columns" rail={
        <PdoContextSidebar scope={scope} page="threads" threadHref={threadHref} />
      }>
        {settingsSection && <ComputerSetupPanel key={viewKey} organizationPublicId={scope.organizationPublicId}
          projectPublicId={scope.projectPublicId} section={settingsSection} onReturn={returnToThread} />}
        <div ref={threadWorkspace} hidden={workspaceHidden} inert={workspaceHidden || undefined}
          aria-hidden={workspaceHidden || undefined} className="pdo-thread-workspace monaco-workbench agent-sessions-workbench jwc-workbench-shell min-h-0 min-w-0 flex-1"
          style={{
            display: workspaceHidden ? 'none' : 'flex',
            '--pdo-threads-list-width': !threadsUseDrawer && listBounds.width ? `${listBounds.width}px` : undefined,
          } as CSSProperties}
          data-testid="workspace-view">
          {threadsVisible && (threadsUseDrawer ? (
            <Drawer open onOpenChange={(open) => { if (!open) closeThreads() }}>
              <DrawerContent side="left" className="pdo-thread-list-drawer gap-0" finalFocus={threadToggle} showCloseButton={false}>
                <DrawerTitle className="sr-only">Threads</DrawerTitle>
                {threadList}
              </DrawerContent>
            </Drawer>
          ) : threadList)}
          {threadsVisible && !threadsUseDrawer && listBounds.width > 0 &&
            <GroupThreadsDivider width={listBounds.width} min={listBounds.min} max={listBounds.max}
              onChange={threadListWidth => updateView({ threadListWidth })} />}
          <div className="pdo-workbench-grid pdo-workbench-panels flex h-full min-h-0 min-w-0 flex-1" ref={workbenchGridRef}>
              <div aria-hidden={conversationHidden || undefined} inert={conversationHidden || undefined}
                className="pdo-workbench-chat flex h-full min-h-0 min-w-0 flex-1 flex-col overflow-hidden bg-background" id="chat">
                  <Sheet className="h-full">
                    <div
                      className="flex h-full min-h-0 min-w-0 flex-1 flex-col gap-0 overflow-hidden"
                      data-testid="chat-conversation-column"
                    >
                      {sessionChatsQuery.isError ? (
                        <header
                          className="flex shrink-0 items-center gap-2 border-b border-border px-2 text-xs text-muted-foreground"
                          data-testid="chat-column-tabs-row"
                          role="alert"
                          style={{ height: 'var(--shell-chrome-header, 36px)' }}
                        >
                          <span className="truncate">Chats unavailable</span>
                          <button
                            className="ml-auto rounded-sm px-1.5 py-0.5 text-foreground outline-none hover:bg-muted focus-visible:ring-1 focus-visible:ring-ring"
                            onClick={() => {
                              void sessionChatsQuery.refetch()
                            }}
                            type="button"
                          >
                            Retry
                          </button>
                        </header>
                      ) : (
                        <>
                          <SessionChatTabs
                          activeChatHash={activeChatHash}
                          chats={chatTabs}
                          leading={<div className="pdo-thread-heading">
                            <button aria-label={threadsVisible ? 'Hide threads' : 'Show project threads'} aria-expanded={threadsVisible}
                              ref={threadToggle} type="button" onClick={() => {
                                if (threadsVisible) { closeThreads(); return }
                                setFocusThreadSearch(true)
                                if (threadsUseDrawer) setThreadsDrawerOpen(true)
                                else setDesktopThreadsOpen(true)
                              }}><IconMessages aria-hidden="true" className="size-4" /></button>
                            {activeChat && !activeChat.isMain && conversationTitle.data?.title && <h2>{conversationTitle.data.title}</h2>}
                          </div>}
                          creating={createChildChat.isPending}
                          onCloseChat={(chatHash) => {
                            void closeChildChat(chatHash)
                          }}
                          onReorderChats={(chatHashes) => {
                            startReorderChildChats(chatHashes)
                          }}
                          onSelectChat={(chatHash) => {
                            void selectChildChat(chatHash)
                          }}
                          reordering={reorderChildChats.isPending || chatTransitionPending}
                          renderActiveTab={activeChat ? trigger => (
                            <SessionChatTitle chat={activeChat} scope={scope} key={`${viewKey}:${activeChatHash}`}>
                              {trigger}
                            </SessionChatTitle>
                          ) : undefined}
                          trailing={(
                            <>
                              {canManageAgentsInChat(activeChat, requestedChatHash, chatTransitionPending) && (
                                <>
                                  <RoomAgentAvatarStrip
                                    chatHash={activeChatHash}
                                    organizationPublicId={scope.organizationPublicId}
                                    projectPublicId={scope.projectPublicId}
                                    sessionHash={scope.sessionHash}
                                    visibleLimit={1}
                                  />
                                  <AgentJoinMenu
                                    chatHash={activeChatHash}
                                    compact
                                    onInsertMention={insertComposerText}
                                    organizationPublicId={scope.organizationPublicId}
                                    projectPublicId={scope.projectPublicId}
                                    sessionHash={scope.sessionHash}
                                  />
                                </>
                              )}
                              <span className="inline-flex shrink-0 items-center gap-1 px-1 text-xs text-muted-foreground" data-testid="chat-connection-status" role="status" title={roomLive ? 'Connected' : connectionState === 'connecting' ? 'Connecting' : 'Disconnected'}>
                                <span aria-hidden="true" className={cn('size-1.5 rounded-full', roomLive ? 'bg-emerald-500' : connectionState === 'connecting' ? 'bg-amber-400' : 'bg-muted-foreground')} />
                                <span className="sr-only">{roomLive ? 'Connected' : connectionState === 'connecting' ? 'Connecting' : 'Disconnected'}</span>
                              </span>
                              <ThreadToolsMenu compact onTool={openThreadTool} />
                              <DropdownMenu>
                                <IconTooltip label="Conversation menu">
                                  <DropdownMenuTrigger asChild>
                                    <button
                                      aria-label="Conversation menu"
                                      className="flex size-7 shrink-0 items-center justify-center rounded-sm text-foreground outline-none hover:bg-muted focus-visible:ring-2 focus-visible:ring-ring/60 active:scale-[0.96]"
                                      disabled={chatTransitionPending}
                                      type="button"
                                    >
                                      <ChatHeaderMenuIcon />
                                    </button>
                                  </DropdownMenuTrigger>
                                </IconTooltip>
                                <DropdownMenuContent align="end" className="w-44" sideOffset={4}>
                                  <DropdownMenuItem onSelect={handleOpenRecentChats}>
                                    <PhosphorHistoryIcon />
                                    History
                                  </DropdownMenuItem>
                                  <DropdownMenuSeparator />
                                  {sessionChatsQuery.data?.items
                                    .filter((chat) => !chat.archivedAt)
                                    .sort((left, right) => left.position - right.position)
                                    .map((chat) => (
                                      <DropdownMenuItem
                                        aria-checked={chat.isOpen}
                                        disabled={
                                          changeChatOpenState.isPending
                                          || reorderChildChats.isPending
                                          || chatTransitionPending
                                          || (chat.isOpen && chatTabs.length <= 1)
                                          || (
                                            !chat.isOpen
                                            && chatTabs.length >= MAX_OPEN_SESSION_CHATS
                                          )
                                        }
                                        key={chat.chatHash}
                                        role="menuitemcheckbox"
                                        onSelect={() => {
                                          if (chat.isOpen) {
                                            void closeChildChat(chat.chatHash)
                                          } else {
                                            void reopenChildChat(chat)
                                          }
                                        }}
                                      >
                                        <span
                                          aria-hidden="true"
                                          className="flex size-4 shrink-0 items-center justify-center"
                                        >
                                          {chat.isOpen ? <PhosphorCheckIcon className="size-3.5" /> : null}
                                        </span>
                                        <span className="truncate">{chat.title}</span>
                                      </DropdownMenuItem>
                                    ))}
                                  <DropdownMenuSeparator />
                                  <DropdownMenuItem
                                    disabled={
                                      createChildChat.isPending
                                      || chatTransitionPending
                                      || chatTabs.length >= MAX_OPEN_SESSION_CHATS
                                    }
                                    onSelect={startCreateChildChat}
                                  >
                                    <PhosphorPlusIcon className="size-4" />
                                    New chat
                                    <span className="ml-auto text-[10px] text-muted-foreground">
                                      {chatTabs.length}/{MAX_OPEN_SESSION_CHATS}
                                    </span>
                                  </DropdownMenuItem>
                                </DropdownMenuContent>
                              </DropdownMenu>
                            </>
                          )}
                          />

                        </>
                      )}
                      <div
                        className="flex h-full min-h-0 min-w-0 flex-1 flex-col overflow-hidden"
                        data-session-hash={scope.sessionHash}
                        data-chat-hash={activeChatHash}
                        key={activeChatHash}
                      >
                    {/*
                      Agents-style sparse chat field. Messages scroll above;
                      composer stays in-flow below so text never slides under.
                    */}
                    <div className="flex min-h-0 min-w-0 flex-1 flex-col p-0.5">
                      {resultEntries.length > 0 && <div className="pdo-thread-results">
                        <button type="button" onClick={() => selectToolResult(resultEntries[resultEntries.length - 1]!.event)}>
                          <PhosphorFileTextIcon className="shrink-0" size={14} /> Inspection results <span>{resultEntries.length}</span>
                        </button>
                      </div>}
                      <div className="relative min-h-0 min-w-0 flex-1 overflow-hidden">
                      <Conversation className="h-full min-h-0 min-w-0">
                        <ConversationContent
                          className="mx-auto w-full min-w-0 max-w-[var(--shell-content-max,950px)] gap-3 px-3 pb-4 pt-3"
                          scrollClassName="min-w-0 overflow-x-hidden"
                        >
                          {connectionNotice ? (
                            <div
                              className="rounded-card border border-border bg-card px-3 py-2 text-sm text-card-foreground shadow-sm"
                              data-testid="chat-connection-notice"
                              data-ws-close-code={closeReason?.code ?? ''}
                            >
                              <div className="font-medium text-foreground">
                                {connectionNotice.title}
                              </div>
                              {connectionNotice.detail ? (
                                <div className="mt-1 text-xs text-muted-foreground">
                                  {connectionNotice.detail}
                                </div>
                              ) : null}
                              <div className="mt-1 text-xs text-muted-foreground">
                                {connectionNotice.action}
                              </div>
                              {closeReason?.kind === 'scope_not_found' ? (
                                <div className="mt-3 flex flex-wrap gap-2">
                                  <Button
                                    disabled={createSession.isPending}
                                    onClick={handleNewSession}
                                    size="sm"
                                    type="button"
                                  >
                                    + New
                                  </Button>
                                  <Button
                                    onClick={handleOpenRecentChats}
                                    size="sm"
                                    type="button"
                                    variant="outline"
                                  >
                                    Recent chats
                                  </Button>
                                </div>
                              ) : closeReason?.kind === 'transport_closed' ? (
                                <div className="mt-3">
                                  <Button
                                    onClick={reconnect}
                                    size="sm"
                                    type="button"
                                    variant="outline"
                                  >
                                    Reconnect
                                  </Button>
                                </div>
                              ) : null}
                            </div>
                          ) : null}
                          {chatMessages.length === 0 ? (
                            <div
                              aria-hidden="true"
                              className="mx-auto min-h-[12rem] w-full max-w-[var(--shell-composer-max)]"
                              data-testid="chat-empty-surface"
                            />
                          ) : (
                            chatMessages.map((m, i) => {
                              const messageId = m.raw?.id
                              const canReply = !readOnlyChat && m.raw && (m.raw.type === 'message' || m.raw.type === 'chat') && m.raw.sender !== 'system'
                                && typeof messageId === 'number' && Number.isInteger(messageId)
                                && messageId >= 0 && messageId <= 2147483647
                                && canManageAgentsInChat(activeChat, requestedChatHash, chatTransitionPending)
                              return (
                              <div key={m.id ?? `${m.role}-${i}`} data-message-uid={m.raw?.uid} data-message-sequence={m.raw?.id} data-message-sender={m.sender}
                                onClickCapture={openLinkedWork}>
                                <WorkbenchChatMessage index={i} message={m} linkRendering={linkRendering} groupChat={groupChat}
                                  parent={m.raw?.reply_to == null ? undefined : messageParents.get(m.raw.reply_to)}
                                  onReply={canReply ? () => {
                                  setReplyTarget({ messageId, sender: m.sender || 'message' })
                                  composerTextareaRef.current?.focus()
                                } : undefined} />
                              {m.raw && resultEntries.filter(entry => matchesResultSource(entry.event, m.raw!, viewScope))
                                .map(entry => <div key={workbenchResultKey(entry.event)} className="mx-auto w-full max-w-[var(--shell-composer-max)]"
                                  data-testid="transcript-inspection" data-source-sequence={m.raw?.id}>
                                  <ToolResultCard entry={entry} agentLabel={labelFor(entry.event.agentPublicId)} onSelect={() => selectToolResult(entry.event)} />
                                </div>)}
                              </div>
                              )
                            })
                          )}
                        </ConversationContent>
                        <ConversationScrollButton className="bottom-4" />
                      </Conversation>
                      </div>
                      <div className="shrink-0 px-3 pb-3 pt-1">
                        <div className="mx-auto grid w-full min-w-0 max-w-[var(--shell-composer-max)] gap-1.5">
                          <ScheduleStrip schedules={schedules} />
                          {view.pendingResultKeys.some(key => inspection?.results[key]) &&
                            <Button type="button" variant="ghost" size="sm" className="justify-self-start"
                              onClick={() => { const key = view.pendingResultKeys.find(k => inspection?.results[k]); if (key && inspection) selectToolResult(inspection.results[key].event) }}>
                              New inspection results ({view.pendingResultKeys.filter(key => inspection?.results[key]).length})
                            </Button>}
                          {inspection && (inspection.notice || inspection.capability?.snapshot_supported && Object.keys(inspection.requests).length > 0) &&
                            <div role="region" aria-label="File inspection status" aria-live="polite" className="grid max-h-28 gap-1 overflow-y-auto text-xs">
                              {inspection.notice && <p>{inspection.notice}</p>}
                              {inspection.capability?.snapshot_supported && Object.values(inspection.requests).map(entry => {
                                const result = resultEntries.find(r => r.event.deliveryId === entry.receipt?.delivery_id && r.event.toolCallId === entry.receipt?.tool_call_id)
                                if (entry.state === 'accepted' && result && terminalResult(result.event.status) && !result.conflict) return null
                                return <div className="flex flex-wrap items-center gap-x-2" key={entry.request.request_id} data-inspection-state={entry.state}>
                                  <span>{entry.request.resource.path} · {entry.state === 'pending' ? 'Waiting for receipt' : entry.state === 'accepted' ? 'Inspection accepted' : entry.state === 'unknown' ? 'Outcome unknown' : entry.state === 'conflict' ? 'Conflicting inspection' : 'Request rejected'}</span>
                                  {entry.message && <span>{entry.message}</span>}
                                  {entry.cancellation && <span>{entry.cancellation.message}</span>}
                                  {entry.state === 'unknown' && inspection.capability?.snapshot_supported && <Button type="button" size="sm" variant="ghost"
                                    onClick={() => activeRoomConnection?.checkFileInspections()}>Check result history</Button>}
                                  {entry.state === 'unknown' && <Button type="button" size="sm" variant="ghost" disabled={!inspection.capability?.lookup_supported}
                                    onClick={() => activeRoomConnection?.retryFileInspection(entry.request.request_id)}>Retry same request</Button>}
                                  {entry.state === 'accepted' && <Button type="button" size="sm" variant="ghost" disabled={!inspection.capability?.cancel_supported || result?.conflict || entry.cancellation?.phase === 'pending'}
                                    onClick={() => activeRoomConnection?.cancelFileInspection(entry.request.request_id)}>Cancel inspection</Button>}
                                </div>
                              })}
                            </div>}
                          <div aria-live="polite" aria-label="Message delivery status" role="region" tabIndex={0} className="grid max-h-36 min-w-0 gap-1 overflow-y-auto overscroll-contain text-xs" data-testid="ordinary-submission-status">
                            {!ordinarySubmitAvailable(activeRoomConnection?.submissionCapability ?? null) && <p className="text-muted-foreground">Sending is unavailable in this chat. Your draft is kept.</p>}
                            {activeRoomConnection?.submissionStates.map((entry) => <div key={entry.request.submission_id} data-submission-id={entry.request.submission_id} data-state={entry.state} className="min-w-0 rounded-lg bg-muted/40 px-2 py-1.5">
                              {entry.receipt?.state !== 'deleted' && !(entry.receipt && roomMessages.some(message => message.uid === entry.receipt?.source_message_uid && message.id === entry.receipt?.source_message_id))
                                && <p className="break-words whitespace-pre-wrap">{entry.request.text}</p>}
                              <div className="flex flex-wrap items-center gap-x-2 gap-y-1"><span>{entry.state === 'failed' && entry.error?.code === 'message.recipient_unavailable'
                                ? 'An agent is unavailable or the name was not recognized. Check the To menu and edit your draft.'
                                : submissionStatusLabel(entry)}</span>
                                {(entry.state === 'unknown' || entry.state === 'failed') && <>
                                  <Button type="button" disabled={!roomLive || !activeRoomConnection.submissionCapability?.status_supported} size="sm" variant="ghost" className="h-6 px-1 text-xs" onClick={() => activeRoomConnection.checkOrdinarySubmission(entry.request.submission_id)}>Check status</Button>
                                  <Button type="button" disabled={readOnlyChat || !roomLive || !ordinarySubmitAvailable(activeRoomConnection.submissionCapability) || !activeRoomConnection.submissionCapability?.status_supported} size="sm" variant="ghost" className="h-6 px-1 text-xs" onClick={() => retryComposerSubmission(entry.request.submission_id)}>Check and retry</Button>
                                </>}
                              </div>
                            </div>)}
                            {composerError && <p role="alert" className="text-destructive">{composerError}</p>}
                            {oneShotNotice && <p role="status" className="text-muted-foreground">{oneShotNotice}</p>}
                          </div>
                          {shareAsPlan ? (
                            <div className="flex min-h-7 items-center px-1">
                              <Button
                                aria-label="Remove Plan from next message"
                                className="relative h-7 gap-1.5 rounded-md px-2 text-xs after:absolute after:-inset-1.5 after:content-[''] active:scale-95"
                                onClick={() => changePlanChatHash(null)}
                                size="sm"
                                type="button"
                                variant="secondary"
                              >
                                <PhosphorListChecksIcon size={14} />
                                <span>Plan</span>
                                <PhosphorXIcon size={12} />
                              </Button>
                            </div>
                          ) : null}
                          {showVoicePanel ? (
                            <div className="grid min-w-0 gap-2 rounded-xl bg-muted/45 p-2 text-muted-foreground shadow-[0_1px_3px_rgba(0,0,0,0.10)]">
                              <div className="flex min-w-0 items-center justify-between gap-2">
                                <div className="flex min-w-0 items-center gap-2">
                                  <span className="px-1 text-xs font-medium text-foreground">Live voice</span>
                                  <MicSelector onValueChange={setSelectedMicId} value={selectedMicId}>
                                    <MicSelectorTrigger
                                      aria-label="Select microphone"
                                      className="h-8 max-w-48 px-2 text-xs"
                                      size="xs"
                                      type="button"
                                      variant="outline"
                                    >
                                      <MicSelectorValue className="truncate" />
                                    </MicSelectorTrigger>
                                    <MicSelectorContent>
                                      <MicSelectorInput />
                                      <MicSelectorList>
                                        {(devices) => (
                                          <>
                                            <MicSelectorEmpty />
                                            {devices.map((device) => (
                                              <MicSelectorItem key={device.deviceId} value={device.deviceId}>
                                                <MicSelectorLabel device={device} />
                                              </MicSelectorItem>
                                            ))}
                                          </>
                                        )}
                                      </MicSelectorList>
                                    </MicSelectorContent>
                                  </MicSelector>
                                </div>
                                <Button
                                  aria-label="Close voice controls"
                                  disabled={isVoiceInputBusy}
                                  onClick={() => {
                                    setVoiceModeOpen(false)
                                    setVoiceError(null)
                                  }}
                                  size="icon-sm"
                                  type="button"
                                  variant="ghost"
                                >
                                  <PhosphorXIcon size={14} />
                                </Button>
                              </div>
                              <LiveVoiceController
                                audioDeviceId={selectedMicId}
                                lastAcknowledgedRoomCursor={String(
                                  chatMessages.at(-1)?.id ?? activeChatHash ?? 'room-initial'
                                )}
                                organizationPublicId={scope.organizationPublicId}
                                projectPublicId={scope.projectPublicId}
                                sessionHash={scope.sessionHash}
                              />
                            </div>
                          ) : null}
                          {replyTarget && (
                            <div aria-label="Reply target" role="group"
                              className="flex min-w-0 items-center gap-1.5 rounded-md border border-border px-2 py-0.5 text-xs">
                              <Reply aria-hidden="true" className="size-3.5 shrink-0 text-muted-foreground" />
                              <span className="flex-1 truncate">Replying to {replyTarget.sender}</span>
                              <Button aria-label="Clear reply target" size="icon-sm" type="button" variant="ghost"
                                onClick={() => setReplyTarget(null)}>
                                <PhosphorXIcon aria-hidden="true" size={14} />
                              </Button>
                            </div>
                          )}
                          {groupChat && <GroupChatControls members={groupChat.members} draft={composerText}
                            onMention={insertComposerText} onText={() => focusSharedThread()}
                            onCall={unavailableCall} readOnly={readOnlyChat} />}
                          {readOnlyChat && <p role="status" className="text-xs text-muted-foreground">You can read this thread as a viewer.</p>}
                          <PromptInput
                            className="pdo-thread-composer w-full min-w-0"
                            globalDrop
                            multiple
                            onSubmit={handleComposerSubmit}
                            onSubmitCapture={captureComposerSubmit}
                            // Only the scoped receipt/revision owner may clear this draft.
                            // Shared PromptInput resets its native form before awaiting onSubmit.
                            onResetCapture={(event) => event.preventDefault()}
                          >
                            <PromptInputHeader className="order-first hidden w-full basis-full justify-start px-1 pb-1 pt-0 has-[*]:flex">
                              <ComposerAttachmentsDisplay />
                            </PromptInputHeader>
                            <PromptInputBody>
                              <PromptInputTextarea
                                className="min-h-8 max-h-36 flex-1 px-1 py-1.5 text-[13px] leading-snug"
                                onChange={handleComposerTextChange}
                                readOnly={readOnlyChat}
                                ref={composerTextareaRef}
                                placeholder={
                                  shareAsPlan
                                    ? 'Write the plan, then send'
                                    : chatMessages.length > 0
                                      ? 'Add a follow-up'
                                      : 'Message the room'
                                }
                                style={composerInputTypographyStyle}
                                value={composerText}
                              />
                            </PromptInputBody>
                            <PromptInputInlineStart className="gap-0 pr-0.5">
                              <PromptInputActionMenu>
                                <PromptInputActionMenuTrigger
                                  aria-label="Add context"
                                  className="size-7 shrink-0 rounded-full text-muted-foreground hover:text-foreground"
                                  tooltip="Add context"
                                >
                                  <PhosphorPlusIcon className="size-3.5" />
                                </PromptInputActionMenuTrigger>
                                <PromptInputActionMenuContent>
                                  <PromptInputActionAddAttachments />
                                  <PromptInputActionAddScreenshot />
                                  <DropdownMenuItem
                                    disabled={!activeChatHash}
                                    onSelect={() => {
                                      changePlanChatHash(activeChatHash)
                                    }}
                                  >
                                    <PhosphorListChecksIcon size={18} />
                                    Plan
                                  </DropdownMenuItem>
                                  <DropdownMenuCheckboxItem
                                    checked={useWebSearch}
                                    onCheckedChange={() => toggleWebSearch()}
                                  >
                                    <PhosphorGlobeIcon size={18} />
                                    Web search
                                  </DropdownMenuCheckboxItem>
                                  <DropdownMenuCheckboxItem
                                    checked={voiceModeOpen}
                                    onCheckedChange={(checked) => {
                                      const nextOpen = Boolean(checked)
                                      setVoiceModeOpen(nextOpen)
                                      if (!nextOpen && !isVoiceInputBusy) {
                                        setVoiceError(null)
                                      }
                                    }}
                                  >
                                    <PhosphorMicrophoneIcon className="size-4" />
                                    Voice options
                                  </DropdownMenuCheckboxItem>
                                </PromptInputActionMenuContent>
                              </PromptInputActionMenu>
                              <ScheduleMessageButton
                                channel={CHAT_CHANNEL}
                                className="-ml-1 size-7 shrink-0 rounded-full"
                                composerText={composerText}
                                onScheduled={(schedule) => {
                                  applySchedule(schedule)
                                  setComposerText('')
                                }}
                              />
                            </PromptInputInlineStart>
                            <PromptInputInlineEnd>
                              <SpeechInput
                                aria-label="Dictate message"
                                audioDeviceId={selectedMicId}
                                className="size-7 shrink-0 rounded-none bg-transparent text-muted-foreground shadow-none hover:bg-transparent hover:text-foreground active:scale-95"
                                disabled={voiceInputDisabled}
                                onAudioRecorded={transcribeAudioBlob}
                                onError={(error) => {
                                  setVoiceModeOpen(true)
                                  setVoiceError(error.message || 'Microphone unavailable.')
                                }}
                                onStateChange={setVoiceInputState}
                                onTranscriptionChange={handleTranscriptionChange}
                                preferMediaRecorder
                                size="icon-sm"
                                variant="ghost"
                              />
                              <ComposerSendControls text={composerText} available={!readOnlyChat && ordinarySubmitAvailable(activeRoomConnection?.submissionCapability ?? null)} oneShotReady={!readOnlyChat && roomLive && Boolean(account?.user.id)} />
                            </PromptInputInlineEnd>
                          </PromptInput>
                        </div>
                      </div>
                    </div>
                      </div>
                    </div>
                  </Sheet>
              </div>

              {hasWork && !workspaceHidden && !dockIsDrawer && !isDockFullscreen && (
                <ThreadWorkDockDivider key={dockDragContext} workspace={threadWorkspace} geometry={dockGeometry}
                  preview={activeDockDrag} dragContext={dockDragContext}
                  onPreview={previewDockDrag} onCommit={commitDockDrag} onCancel={cancelDockDrag}
                  onResize={dockPercent => { setDockDrag(null); updateView({ dockPercent, dockResized: true, dockRestorePercent: null }) }}
                  onClose={closeWorkDock} />
              )}
              {!workspaceHidden && (hasWork || isDockFullscreen) && renderDock(
                <>
                {view.destination === 'projectFiles' && (
                  <ThreadWorkFiles
                    organizationPublicId={scope.organizationPublicId}
                    projectPublicId={scope.projectPublicId}
                    assetId={view.projectFileId}
                    onSelect={(projectFileId) => updateView({ projectFileId })}
                  />
                )}
                {visibleCanvas && (
                  <ThreadWorkCanvas key={visibleCanvas.id} canvas={visibleCanvas}
                    onChange={(patch) => changeWorkCanvas(visibleCanvas.id, patch)} />
                )}
                <div hidden={workHidden || view.destination !== 'files'} inert={workHidden || view.destination !== 'files' || undefined} style={{ display: !workHidden && view.destination === 'files' ? 'flex' : 'none' }} className="h-full min-h-0 flex-col" data-testid="retained-files-view">
                  {selectedResult?.event.resource && !selectedResult.conflict && boundFile && fileMatchesReference(selectedResult.event.resource, boundFile) &&
                    <p className="truncate border-b border-border px-3 py-1 text-xs text-muted-foreground" data-testid="result-file-header">
                      {selectedResult.event.resource.path} · {labelFor(selectedResult.event.agentPublicId) ?? selectedResult.event.agentPublicId} · {selectedResult.event.resource.revision.slice(0, 12)}
                    </p>}
                  {currentEditorInput?.kind === 'file' && <div className="flex flex-wrap items-center gap-2 border-b border-border px-3 py-1.5 text-xs" aria-label="Inspect selected file" role="group">
                    {inspection?.capability?.request_supported ? <>
                      <select className="min-w-0 max-w-full rounded border border-border bg-background p-1" aria-label="Inspection agent" value={recipient?.public_id ?? ''}
                        onChange={event => setInspectionAgent(event.target.value)}>
                        <option value="">{agents.length ? 'Choose an agent' : 'No eligible agent'}</option>
                        {agents.map(agent => <option key={agent.public_id} value={agent.public_id}>{agent.label || agent.name}</option>)}
                      </select>
                      <Button type="button" size="sm" variant="outline" disabled={!recipient || !boundFile || !roomLive}
                        onClick={() => recipient && boundFile && activeRoomConnection?.requestFileInspection({ recipient_agent_public_id: recipient.public_id,
                          resource: { kind: 'file_ref', repository_public_id: boundFile.repository_public_id, repository_attachment_public_id: boundFile.repository_attachment_public_id,
                            path: boundFile.path, expected_revision: boundFile.revision } })}>Inspect saved file</Button>
                    </> : <span className="text-muted-foreground">{inspection?.capability?.scope_kind === 'child' ? 'File inspection is available in main chat only.'
                      : inspection?.capability?.reason ? toolErrorMessages[inspection.capability.reason] : 'File inspection is unavailable in this chat.'}</span>}
                  </div>}
                      <Tabs
                        className="content flex h-full min-h-0 flex-col"
                        onValueChange={handleAuxiliaryTabChange}
                        orientation="horizontal"
                        value={activeAuxiliaryTab}
                      >
                        <DockWorkspace
                          main={
                            <ChangesFilesOwnedContent
                              active={!workHidden && view.destination === 'files' && !workspaceHidden}
                              capabilities={workspaceCapabilitiesQuery.data}
                              controller={workspaceDocuments}
                              editorInput={currentEditorInput}
                              filesTarget={workspaceFilesTarget}
                              headerNavigation={auxiliaryTabNavigation}
                              key={workspaceAuthorityKey}
                              onCloseInput={requestCloseWorkspaceEditor}
                              onOpenResource={openWorkspaceEditor}
                              onSelectFilesTarget={setWorkspaceFilesTarget}
                              onSaveDocument={saveWorkspaceDocument}
                              scope={scope}
                            />
                          }
                          showHeader={false}
                          showHeaderTitle={false}
                          title="Changes and Files"
                        />
                      </Tabs>
                </div>
                {view.destination === 'agents' && !workspaceHidden && (
                  <section className="p-4" aria-label="Members">
                    <h2 className="mb-4 text-sm font-medium">Room members</h2>
                    {canManageAgentsInChat(activeChat, requestedChatHash, chatTransitionPending) ? (
                      <div className="flex min-w-0 items-center gap-1" key={viewKey}>
                        <RoomAgentAvatarStrip
                          chatHash={activeChatHash}
                          organizationPublicId={scope.organizationPublicId}
                          projectPublicId={scope.projectPublicId}
                          sessionHash={scope.sessionHash}
                        />
                      </div>
                    ) : (
                      <p className="text-sm text-muted-foreground">Open the main chat to call or stop an agent.</p>
                    )}
                  </section>
                )}
                {view.destination === 'activity' && <AdjacentWorkPane headingRef={activityHeading} header="File inspection activity" selected={selectedResult}
                  entries={resultEntries} labelFor={labelFor} pinned={!!selectedResult && view.pinnedResultKey === view.selectedResultKey}
                  following={!!selectedResult && view.followRunId === selectedResult.event.runId}
                  onSelect={selectToolResult} onOpen={event => void openToolResult(event)}
                  onPin={() => selectedResult && updateView({ pinnedResultKey: view.pinnedResultKey === view.selectedResultKey ? null : view.selectedResultKey })}
                  onFollow={() => selectedResult && updateView({ followRunId: view.followRunId === selectedResult.event.runId ? null : selectedResult.event.runId })}
                  onClose={closeToolActivity}>
                  {openResultNotice && <p role="alert" className="text-sm">{openResultNotice}</p>}
                  {inspection?.capability?.snapshot_supported && <Button type="button" variant="ghost" size="sm" onClick={() => activeRoomConnection?.checkFileInspections()}>Refresh result history</Button>}
                </AdjacentWorkPane>}
                {(isDockFullscreen || ['image', 'browser', 'tasker', 'notes', 'terminal', 'reactFlow', 'jsonEditor'].includes(view.destination)) && (
                  <SessionDockSurface activeTab={activeDockTab} onCloseFullscreen={closeDockFullscreen}
                    onExpand={expandDock} onOpenWindow={openDockWindow} onTabChange={openDockTab}
                    presentation={isDockFullscreen ? 'fullscreen' : 'embedded'} scope={activeDockScope} />
                )}
                </>,
              )}
          </div>
        </div>
      </AppShell>
      <WorkspaceDocumentDialogs
        onCancel={cancelWorkspaceDialog}
        onDiscard={discardWorkspaceDialog}
        onSave={saveWorkspaceDialog}
        request={workspaceDialog}
      />
    </TooltipProvider>
  )
}

function formatAudioSize(bytes: number) {
  if (bytes < 1024) {
    return `${bytes} B`
  }
  return `${Math.round(bytes / 1024)} KB`
}

function StandaloneSessionDock({ feature }: { feature: DockFeatureSlug }) {
  const scope = useSessionScope()
  const navigate = useNavigate()
  const [searchParams] = useSearchParams()
  const activeTab = dockTabForFeature(feature)
  const featureScope = useMemo(
    () => createSessionFeatureScope(scope, feature),
    [
      feature,
      scope.organizationPublicId,
      scope.projectPublicId,
      scope.sessionHash,
    ],
  )

  useEffect(() => {
    try {
      window.opener = null
    } catch {
      // Some browser policies already isolate the window and make opener immutable.
    }
  }, [])

  const changeFeature = useCallback((tab: DockTabId) => {
    const nextSearch = new URLSearchParams(searchParams)
    nextSearch.set('presentation', 'window')
    navigate(routeWithSearchParams(
      projectSessionActivityRoute({
        ...scope,
        activity: dockSlugForTab(tab),
      }),
      nextSearch,
    ), { replace: true })
  }, [navigate, scope, searchParams])

  const closeWindow = useCallback(() => {
    window.close()
    window.setTimeout(() => {
      if (!window.closed) {
        const chatHash = searchParams.get('chat')?.trim()
        navigate(routeWithSearchParams(
          chatHash
            ? projectSessionChatRoute({ ...scope, chatHash })
            : projectSessionRoute(scope),
          searchForChatRoute(searchParams),
        ), { replace: true })
      }
    }, 0)
  }, [navigate, scope, searchParams])

  return (
    <main
      className="h-dvh w-screen overflow-hidden bg-[var(--vscode-agentsPanel-background)] text-foreground"
      data-testid="standalone-session-dock"
    >
      <SessionDockSurface
        activeTab={activeTab}
        onCloseWindow={closeWindow}
        onTabChange={changeFeature}
        presentation="window"
        scope={featureScope}
      />
    </main>
  )
}

function SessionActivityNotFound({
  activity,
  scope,
}: {
  activity: string
  scope: ClientSessionScope
}) {
  return (
    <main
      className="flex min-h-screen items-center justify-center bg-background p-6 text-foreground"
      data-testid="session-activity-not-found"
    >
      <section className="w-full max-w-md rounded-lg border border-border bg-card p-5 shadow-sm">
        <p className="text-xs font-medium uppercase tracking-wide text-muted-foreground">
          Session activity not found
        </p>
        <h1 className="mt-2 text-lg font-semibold">{activity || 'Unknown activity'}</h1>
        <p className="mt-2 text-sm text-muted-foreground">
          This activity is not available in the requested project session.
        </p>
        <Button asChild className="mt-4" variant="outline">
          <a href={projectSessionRoute(scope)}>Return to chat</a>
        </Button>
      </section>
    </main>
  )
}

export default function WorkbenchPage() {
  const params = useParams<{
    activity?: string
    chatHash?: string
    organizationPublicId?: string
    projectPublicId?: string
    sessionHash?: string
  }>()
  const { account, isAccountLoading, isAuthenticated } = useAuth()
  const [routeSearchParams] = useSearchParams()
  const routeChatHash = params.chatHash?.trim() || null
  const rawActivity = params.activity?.trim() ?? ''
  const activity = routeChatHash ? 'chat' : parseSessionActivity(rawActivity)
  const requestedPresentation = routeSearchParams.get('presentation')
  const scope = parseSessionScopeFromParams({
    sessionHash: params.sessionHash,
    organizationPublicId: params.organizationPublicId,
    projectPublicId: params.projectPublicId,
  })
  const accountOrganizationPublicId = account?.organization?.public_id?.trim() ?? null
  const routeOrganizationMatchesAccount =
    !scope ||
    !accountOrganizationPublicId ||
    scope.organizationPublicId
      === canonicalOrganizationPublicId(accountOrganizationPublicId)

  useEffect(() => {
    if (
      scope
      && accountOrganizationPublicId
      && routeOrganizationMatchesAccount
    ) {
      storeSessionScope(scope)
    }
  }, [accountOrganizationPublicId, routeOrganizationMatchesAccount, scope])

  if (isAuthenticated && isAccountLoading) {
    return null
  }

  if (!scope) {
    const defaultRoute = account ? defaultRouteForAuthScope(account) : null
    const organizationPublicId = account?.organization?.public_id?.trim()
    return (
      <Navigate
        to={defaultRoute
          ?? (organizationPublicId
            ? organizationProjectsRoute({ organizationPublicId })
            : APP_ROUTES.organizationUnavailable)}
        replace
      />
    )
  }

  if (!routeOrganizationMatchesAccount) {
    return <Navigate to={APP_ROUTES.organizationUnavailable} replace />
  }

  const dockChatHash = routeSearchParams.get('chat')?.trim() || null
  const requestedChatHash = routeChatHash ?? dockChatHash

  if (
    activity
    && (
      (activity === 'chat' && routeSearchParams.has('presentation'))
      || (
        isDockFeature(activity)
        && requestedPresentation !== null
        && requestedPresentation !== 'window'
      )
    )
  ) {
    return (
      <Navigate
        replace
        to={routeWithSearchParams(
          activity === 'chat'
            ? requestedChatHash
              ? projectSessionChatRoute({ ...scope, chatHash: requestedChatHash })
              : projectSessionRoute(scope)
            : projectSessionActivityRoute({ ...scope, activity }),
          searchWithoutPresentation(routeSearchParams),
        )}
      />
    )
  }

  const sessionContent = activity === 'chat'
    ? <WorkbenchShell requestedChatHash={requestedChatHash} routeDockFeature={null} />
    : activity && isDockFeature(activity)
      ? requestedPresentation === 'window'
        ? <StandaloneSessionDock feature={activity} />
        : <WorkbenchShell requestedChatHash={requestedChatHash} routeDockFeature={activity} />
      : <SessionActivityNotFound activity={rawActivity} scope={scope} />

  return (
    <SessionScopeProvider scope={scope}>
      <ProjectInitializationGate
        chatHash={routeChatHash}
        organizationPublicId={scope.organizationPublicId}
        projectPublicId={scope.projectPublicId}
        sessionHash={scope.sessionHash}
      >
        {sessionContent}
      </ProjectInitializationGate>
    </SessionScopeProvider>
  )
}
