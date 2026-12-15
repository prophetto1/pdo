'use client'

import { Files } from 'lucide-react'
import { type ComponentType, type ReactNode, useCallback, useState } from 'react'

import { useOptionalAppShellRailState } from '@/components/layout/AppShellRailStateProvider'
import {
  Tooltip,
  TooltipContent,
  TooltipProvider,
  TooltipTrigger,
} from '@/components/ui/tooltip'
import { RailAccountFooter } from '@/components/workbench/RailAccountFooter'
import {
  RAIL_SPEC_ICON_STROKE,
  RailAgentsIcon,
  RailHomeIcon,
  RailLayoutCollapseIcon,
  RailLayoutExpandIcon,
  RailPlugIcon,
  RailProjectsIcon,
  RailSettingsIcon,
} from '@/components/workbench/rail-spec-icons'
import { cn } from '@/lib/cn'
import { typographyStyle } from '@/lib/design-system'

import './rail-spec.css'

export type WorkbenchCompactRailItem =
  | 'home'
  | 'projects'
  | 'agents'
  | 'library'
  | 'local-environment'
  | 'admin'

export type WorkbenchCompactRailAccount = {
  avatarUrl?: string
  email?: string
  initials: string
  label: string
  secondaryLabel?: string
  status?: 'online' | 'idle' | 'offline'
}

export type WorkbenchCompactRailEntry = {
  accentColor?: string
  id: string
  label: string
  onSelect?: () => void
}

type WorkbenchCompactRailProps = {
  activeItem?: WorkbenchCompactRailItem
  account?: WorkbenchCompactRailAccount
  className?: string
  defaultExpanded?: boolean
  /** Keep this rail compact and suppress every expand/collapse affordance. */
  fixedCompact?: boolean
  hideAccount?: boolean
  hideAdmin?: boolean
  hideBrand?: boolean
  hideHome?: boolean
  hideLibrary?: boolean
  onBrand?: () => void
  onLogOut?: () => void
  onOpenAdmin?: () => void
  onOpenAgents?: () => void
  onOpenHome?: () => void
  onOpenProjects?: () => void
  onOpenLibrary?: () => void
  onOpenLocalEnvironment?: () => void
}

type RailItemProps = {
  active?: boolean
  compactLabel?: string
  expanded: boolean
  icon: ComponentType<{ className?: string; stroke?: number }>
  label: string
  onClick?: () => void
}

const RailFilesIcon: RailItemProps['icon'] = ({ className, stroke }) => (
  <Files aria-hidden="true" className={className} strokeWidth={stroke} />
)

function RailNavIcon({ icon: Icon }: { icon: RailItemProps['icon'] }) {
  return <Icon className="ic rail-nav-icon" stroke={RAIL_SPEC_ICON_STROKE} />
}

function RailItem({ active, compactLabel, expanded, icon, label, onClick }: RailItemProps) {
  const navButton = (
    <button
      aria-current={active ? 'page' : undefined}
      aria-label={expanded ? undefined : label}
      className={cn('navi active:scale-[0.96]', active && 'on')}
      onClick={onClick}
      style={expanded ? typographyStyle('workbench.railNav') : undefined}
      type="button"
    >
      <RailNavIcon icon={icon} />
      <span className="navi-label">{expanded ? label : (compactLabel ?? label)}</span>
    </button>
  )

  if (expanded) return navButton

  return (
    <Tooltip>
      <TooltipTrigger asChild>{navButton}</TooltipTrigger>
      <TooltipContent side="right" sideOffset={8}>{label}</TooltipContent>
    </Tooltip>
  )
}

function BrandMark({ expanded, onClick }: { expanded: boolean; onClick?: () => void }) {
  if (expanded) {
    return (
      <button
        aria-label="Go home"
        className="brand-text"
        onClick={onClick}
        style={typographyStyle('workbench.brandWordmark')}
        type="button"
      >
        PDO
      </button>
    )
  }

  const button = (
    <button aria-label="Go home" className="brand" onClick={onClick} type="button">
      <span aria-hidden="true" className="brand-monogram">PDO</span>
    </button>
  )

  return (
    <Tooltip>
      <TooltipTrigger asChild>{button}</TooltipTrigger>
      <TooltipContent side="right" sideOffset={8}>Home</TooltipContent>
    </Tooltip>
  )
}

export function WorkbenchCompactRail({
  activeItem = 'home',
  account = {
    initials: 'J',
    label: 'Jon',
    secondaryLabel: 'PDO workspace',
    status: 'online',
  },
  className,
  defaultExpanded = false,
  fixedCompact = false,
  hideAccount = false,
  hideAdmin = false,
  hideBrand = false,
  hideHome = false,
  hideLibrary = false,
  onBrand,
  onLogOut,
  onOpenAdmin,
  onOpenAgents,
  onOpenHome,
  onOpenProjects,
  onOpenLibrary,
  onOpenLocalEnvironment,
}: WorkbenchCompactRailProps) {
  const shellRailState = useOptionalAppShellRailState()
  const [localExpanded, setLocalExpanded] = useState(defaultExpanded)
  const managedExpanded = shellRailState?.railExpanded ?? localExpanded
  const expanded = fixedCompact ? false : managedExpanded
  const setShellRailExpanded = shellRailState?.setRailExpanded
  const setExpanded = useCallback((nextExpanded: boolean) => {
    if (fixedCompact) return
    if (setShellRailExpanded) {
      setShellRailExpanded(nextExpanded)
      return
    }
    setLocalExpanded(nextExpanded)
  }, [fixedCompact, setShellRailExpanded])

  return (
    <TooltipProvider delayDuration={150}>
      <aside
        aria-label="PDO global navigation"
        className={cn(
          'workbench-compact-rail flex h-full shrink-0 flex-col',
          expanded ? 'is-expanded' : 'is-compact',
          fixedCompact && 'is-fixed-compact',
          className,
        )}
        data-global-compact-rail=""
      >
        <div className={cn('brandrow', !expanded && 'is-compact-brand')}>
          {hideBrand ? <div aria-hidden="true" className="brand-slot" /> : (
            <BrandMark expanded={expanded} onClick={onBrand ?? onOpenHome} />
          )}
          {expanded ? (
            <button
              aria-label="Collapse rail"
              className="rail-collapse"
              onClick={() => setExpanded(false)}
              type="button"
            >
              <RailLayoutCollapseIcon className="rail-control-icon" />
            </button>
          ) : fixedCompact ? null : (
            <Tooltip>
              <TooltipTrigger asChild>
                <button
                  aria-label="Expand rail"
                  className="brand-expand-compact"
                  onClick={() => setExpanded(true)}
                  type="button"
                >
                  <RailLayoutExpandIcon className="rail-control-icon" />
                </button>
              </TooltipTrigger>
              <TooltipContent side="right">Expand rail</TooltipContent>
            </Tooltip>
          )}
        </div>

        <nav aria-label="Primary" className="rail-nav rail-nav-primary">
          {hideHome ? null : (
            <RailItem
              active={activeItem === 'home'}
              expanded={expanded}
              icon={RailHomeIcon}
              label="Home"
              onClick={onOpenHome ?? onBrand}
            />
          )}
          <RailItem
            active={activeItem === 'projects'}
            expanded={expanded}
            icon={RailProjectsIcon}
            label="Projects"
            onClick={onOpenProjects}
          />
          <RailItem
            active={activeItem === 'agents'}
            expanded={expanded}
            icon={RailAgentsIcon}
            label="Agents"
            onClick={onOpenAgents}
          />
          {!hideLibrary && (
          <RailItem
            active={activeItem === 'library'}
            expanded={expanded}
            icon={RailFilesIcon}
            label="Files"
            onClick={onOpenLibrary}
          />
          )}
        </nav>

        <div className="rail-spacer" />

        <nav aria-label="Environment and administration" className="rail-nav rail-nav-secondary">
          <RailItem
            active={activeItem === 'local-environment'}
            compactLabel="Local"
            expanded={expanded}
            icon={RailPlugIcon}
            label="Local Environment"
            onClick={onOpenLocalEnvironment}
          />
          {hideAdmin ? null : (
            <RailItem
              active={activeItem === 'admin'}
              expanded={expanded}
              icon={RailSettingsIcon}
              label="Computer setup"
              compactLabel="Computer"
              onClick={onOpenAdmin}
            />
          )}
        </nav>

        <div className="rail-footer">
          {hideAccount ? null : (
            <RailAccountFooter account={account} expanded={expanded} onLogOut={onLogOut} />
          )}
        </div>
      </aside>
    </TooltipProvider>
  )
}
