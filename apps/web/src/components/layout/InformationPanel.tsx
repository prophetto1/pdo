'use client'

import type { ReactNode } from 'react'

import { PageSection } from '@/components/layout/PageLayout'
import {
  Field,
  FieldContent,
  FieldDescription,
  FieldGroup,
  FieldLabel,
} from '@/components/ui/field'
import { cn } from '@/lib/cn'
import { typographyStyle } from '@/lib/design-system'

export const informationPanelGridClass =
  'mx-auto grid w-full max-w-[var(--shell-settings-content-max)] gap-5 px-6 py-6'

export function InformationPanel({
  children,
  title,
}: {
  children: ReactNode
  title: string
}) {
  return (
    <PageSection treatment="contained">
      <header className="border-b border-border px-5 py-3.5">
        <h2 className="text-sm font-semibold">{title}</h2>
      </header>
      <FieldGroup className="gap-0 divide-y divide-border">{children}</FieldGroup>
    </PageSection>
  )
}

export function InformationRow({
  children,
  description,
  descriptionClassName,
  label,
}: {
  children?: ReactNode
  description?: string
  descriptionClassName?: string
  label: string
}) {
  return (
    <Field className="gap-3 px-5 py-4" orientation="responsive">
      <FieldContent className="min-w-0">
        <FieldLabel className="text-[13px] font-medium" style={typographyStyle('ui.body-strong')}>
          {label}
        </FieldLabel>
        {description ? (
          <FieldDescription
            className={cn('max-w-[46ch] text-[11.5px] leading-5', descriptionClassName)}
            style={typographyStyle('ui.caption')}
          >
            {description}
          </FieldDescription>
        ) : null}
      </FieldContent>
      {children ? <div className="flex shrink-0 items-center gap-2">{children}</div> : null}
    </Field>
  )
}
