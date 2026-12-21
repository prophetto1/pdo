'use client'

import { Link, useNavigate } from 'react-router'
import { useAuth } from '@/components/auth/AuthProvider'
import { useRailPopupId } from '@/components/layout/PdoSidebarScopes'
import {
  RailAccountChevronIcon,
  RailMenuLogoutIcon,
} from '@/components/workbench/rail-spec-icons'
import '@/components/workbench/rail-spec.css'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import { ToggleGroup, ToggleGroupItem } from '@/components/ui/toggle-group'
import { useAppTheme } from '@/components/theme/AppThemeProvider'
import { APP_ROUTES } from '@/lib/app-routes'
import { typographyStyle } from '@/lib/design-system'

type RailAccount = {
  avatarUrl?: string
  email?: string
  initials: string
  label: string
  secondaryLabel?: string
  status?: 'online' | 'idle' | 'offline'
}

function presenceStatusClass(status: NonNullable<RailAccount['status']>) {
  switch (status) {
    case 'idle':
      return 'idle'
    case 'offline':
      return 'offline'
    case 'online':
      return 'online'
    default: {
      const exhaustive: never = status
      return exhaustive
    }
  }
}

/** Account card avatar: round size via s24 (24px), s26 (26px), s28 (28px), or s32 (32px). */
function AccountAvatar({
  account,
  size = 's24',
}: {
  account: RailAccount
  size?: 's24' | 's26' | 's28' | 's32'
}) {
  const status = presenceStatusClass(account.status ?? 'online')

  return (
    <div className={`ava ${size}`}>
      {account.avatarUrl ? (
        <img alt="" src={account.avatarUrl} />
      ) : (
        <span>{account.initials}</span>
      )}
      <span aria-hidden="true" className={`pres ${status}`} />
    </div>
  )
}

type RailAccountFooterProps = {
  account: RailAccount
  expanded: boolean
  onLogOut?: () => void
  variant?: 'rail' | 'topbar' | 'sidebar'
}

export function SignedInRailAccountFooter({ expanded, placement = 'sidebar' }: {
  expanded: boolean
  placement?: 'sidebar' | 'topbar'
}) {
  const { account, clearSession } = useAuth()
  const navigate = useNavigate()
  if (!account) return null
  const label = account.user.display_name?.trim() || account.user.email?.split('@')[0] || 'Account'
  const names = label.split(/\s+/)
  const initials = (names[0][0] + (names.length > 1 ? names[names.length - 1][0] : '')).toUpperCase()
  return (
    <div className={placement === 'sidebar' ? 'mt-2 border-t border-border pt-2' : undefined}>
      <RailAccountFooter variant={placement} expanded={expanded}
        account={{ label, initials, email: account.user.email, secondaryLabel: account.organization?.name, status: 'online' }}
        onLogOut={() => { void clearSession().finally(() => navigate('/')) }} />
    </div>
  )
}

export function RailAccountFooter({
  account,
  expanded,
  onLogOut,
  variant = 'rail',
}: RailAccountFooterProps) {
  const { selectedTheme, setTheme } = useAppTheme()
  const popupId = useRailPopupId()
  const selectedBuiltInTheme = selectedTheme === 'day' || selectedTheme === 'night'
    ? selectedTheme
    : ''

  return (
    <DropdownMenu>
      {variant !== 'rail' ? (
        <DropdownMenuTrigger asChild>
          <button
            aria-label={`${account.label} account`}
            className={variant === 'sidebar'
              ? (expanded
                ? 'rail-acct-menu flex min-h-11 w-full items-center gap-2.5 rounded-md px-1.5 py-1 text-left text-foreground hover:bg-muted focus-visible:outline-2 focus-visible:outline-ring'
                : 'rail-acct-menu flex min-h-10 w-full items-center justify-center rounded-md text-foreground hover:bg-muted focus-visible:outline-2 focus-visible:outline-ring')
              : 'rail-acct-menu grid size-[24px] shrink-0 cursor-pointer place-items-center rounded-full border-0 bg-transparent p-0 text-foreground outline-none transition-[transform,opacity] hover:opacity-90 focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-1 active:scale-95'}
            type="button"
          >
            <AccountAvatar account={account} size={variant === 'sidebar' ? (expanded ? 's32' : 's28') : 's24'} />
            {variant === 'sidebar' && expanded && (
              <span className="flex min-w-0 flex-1 flex-col text-left">
                <span className="truncate" style={typographyStyle('workbench.railAccountName')}>{account.label}</span>
                {account.secondaryLabel ? (
                  <span className="truncate text-muted-foreground" style={typographyStyle('workbench.railAccountMeta')}>
                    {account.secondaryLabel}
                  </span>
                ) : null}
              </span>
            )}
          </button>
        </DropdownMenuTrigger>
      ) : expanded ? (
        <div className="acct-foot">
          <DropdownMenuTrigger asChild>
            <button aria-label={`${account.label} account`} className="acct" type="button">
              <AccountAvatar account={account} />
              <div className="meta">
                <div className="n" style={typographyStyle('workbench.railAccountName')}>
                  {account.label}
                </div>
                {account.secondaryLabel ? (
                  <div className="e" style={typographyStyle('workbench.railAccountMeta')}>
                    {account.secondaryLabel}
                  </div>
                ) : null}
              </div>
              <RailAccountChevronIcon className="rail-chevron-icon cv" />
            </button>
          </DropdownMenuTrigger>
        </div>
      ) : (
        <div className="acct-c">
          <DropdownMenuTrigger asChild>
            <button aria-label={`${account.label} account`} className="hit" type="button">
              <AccountAvatar account={account} size="s28" />
            </button>
          </DropdownMenuTrigger>
        </div>
      )}
      <DropdownMenuContent
        align={variant === 'sidebar' ? 'start' : 'end'}
        className="rail-acct-menu menu"
        data-pdo-rail-popup={popupId}
        side={variant === 'topbar' ? 'bottom' : 'right'}
        sideOffset={variant === 'topbar' ? 6 : 8}
      >
        <div className="head">
          <AccountAvatar account={account} />
          <div className="meta">
            <div className="n" style={typographyStyle('workbench.railAccountName')}>
              {account.label}
            </div>
            {account.email ? (
              <div className="e" style={typographyStyle('workbench.railAccountMeta')}>
                {account.email}
              </div>
            ) : account.secondaryLabel ? (
              <div className="e" style={typographyStyle('workbench.railAccountMeta')}>
                {account.secondaryLabel}
              </div>
            ) : null}
          </div>
        </div>
        <div className="flex items-center justify-between gap-4 px-2 py-1.5">
          <span
            className="pl-1 text-xs font-medium text-muted-foreground"
            style={typographyStyle('workbench.railMenuItem')}
          >
            Theme
          </span>
          <ToggleGroup
            aria-label="Theme"
            className="gap-0.5 rounded-md p-0.5"
            onValueChange={(value) => {
              if (value === 'day' || value === 'night') setTheme(value)
            }}
            size="sm"
            type="single"
            value={selectedBuiltInTheme}
          >
            <ToggleGroupItem aria-label="Use Day theme" value="day">
              Day
            </ToggleGroupItem>
            <ToggleGroupItem aria-label="Use Night theme" value="night">
              Night
            </ToggleGroupItem>
          </ToggleGroup>
        </div>
        <div className="grp">
          <DropdownMenuItem asChild className="mi" style={typographyStyle('workbench.railMenuItem')}>
            <Link to={APP_ROUTES.account}>Account</Link>
          </DropdownMenuItem>
          {import.meta.env.VITE_PDO_RELEASE_SHA && (
            <DropdownMenuItem asChild className="mi" style={typographyStyle('workbench.railMenuItem')}>
              <a href="/releases/">
                Release notes
                <code className="ml-auto text-xs text-muted-foreground">
                  {import.meta.env.VITE_PDO_RELEASE_SHA.slice(0, 8)}
                </code>
              </a>
            </DropdownMenuItem>
          )}
          <DropdownMenuItem
            className="mi danger"
            onClick={onLogOut}
            style={typographyStyle('workbench.railMenuItem')}
          >
            <RailMenuLogoutIcon className="rail-menu-icon" />
            Log out
          </DropdownMenuItem>
        </div>
      </DropdownMenuContent>
    </DropdownMenu>
  )
}
