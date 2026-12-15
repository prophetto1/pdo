import type { ReactNode } from 'react'
import { PageHeader } from '@/components/layout/PageLayout'

export function AiConfigurationPageHeader({
  description,
  title,
  trailing,
  embedded = false,
}: {
  description: string
  title: string
  trailing?: ReactNode
  embedded?: boolean
}) {
  const header = <PageHeader title={title} description={description} actions={trailing} />
  return embedded ? header : (
    <div className="shrink-0 border-b border-border px-4 py-4 sm:px-6" data-admin-ai-page-header="">
      {header}
    </div>
  )
}
