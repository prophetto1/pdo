// Adapted from packages/launcher/src/renderer/pages/install/components/marketplace-hero.tsx (MIT package).
import { useId, useMemo, useState } from 'react'
import { ArrowUpRight, ChevronLeft, ChevronRight, Download } from 'lucide-react'

import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardFooter } from '@/components/ui/card'
import type { SetupPreset } from '@/lib/agent-capabilities-api'
import { cn } from '@/lib/cn'

import { AgentIcon } from './agent-icon'
import { describeEntry, isAvailable, runtimeOf, titleOf } from './entry-meta'
import { useHeroCarousel } from './use-hero-carousel'

const MAX_SLIDES = 5
const MAX_TAGS = 4

export function MarketplaceHero({ catalog, active, onOpen }: {
  catalog: SetupPreset[]
  active: boolean
  onOpen: (entry: SetupPreset) => void
}) {
  const [hovered, setHovered] = useState(false)
  const [focused, setFocused] = useState(false)
  const [paused, setPaused] = useState(false)
  const slides = useMemo(() => {
    const fresh = catalog.filter(entry => isAvailable(entry) && entry.state !== 'detected')
    const available = catalog.filter(isAvailable)
    return (fresh.length ? fresh : available.slice(0, 1)).slice(0, MAX_SLIDES)
  }, [catalog])
  const { index, select, prev, next } = useHeroCarousel(slides.length, !active || hovered || focused || paused)
  const headingId = useId()
  if (!slides.length) return null

  return (
    <Card role="region" aria-label="Recommended agents" aria-roledescription="carousel"
      onMouseEnter={() => setHovered(true)} onMouseLeave={() => setHovered(false)}
      onFocus={() => setFocused(true)}
      onBlur={event => { if (!event.currentTarget.contains(event.relatedTarget)) setFocused(false) }}
      onKeyDown={event => {
        if (slides.length < 2) return
        if (event.key === 'ArrowLeft') { event.preventDefault(); prev() }
        if (event.key === 'ArrowRight') { event.preventDefault(); next() }
      }}
      className="shrink-0 gap-0 overflow-hidden py-0 shadow-none">
      <CardContent id={headingId} className="grid grid-cols-1 px-4 py-6 sm:py-8">
        {slides.map((slide, i) => (
          <HeroSlide key={slide.id} slide={slide} active={i === index} onOpen={onOpen} />
        ))}
      </CardContent>
      {slides.length > 1 && (
        <CardFooter className="flex-wrap justify-between gap-3 border-t px-4 py-3">
          <div className="flex shrink-0 items-center gap-1.5">
            {slides.map((slide, i) => (
              <button key={slide.id} type="button" aria-current={i === index} aria-controls={headingId}
                aria-label={'Show ' + titleOf(slide)} title={titleOf(slide)} onClick={() => select(i)}
                className="grid h-7 min-w-4 place-items-center rounded focus-visible:outline-2 focus-visible:outline-ring">
                <span className={cn('h-1.5 rounded-full transition-all motion-reduce:transition-none',
                  i === index ? 'w-6 bg-primary' : 'w-1.5 bg-muted-foreground/50')} />
              </button>
            ))}
          </div>
          <div className="ml-auto flex shrink-0 items-center gap-1">
            <Button type="button" size="sm" variant="ghost" aria-pressed={paused}
              onClick={() => setPaused(value => !value)}>{paused ? 'Play' : 'Pause'}</Button>
            <Button type="button" variant="outline" size="icon-sm" aria-label="Previous recommendation" onClick={prev}><ChevronLeft /></Button>
            <Button type="button" variant="outline" size="icon-sm" aria-label="Next recommendation" onClick={next}><ChevronRight /></Button>
          </div>
        </CardFooter>
      )}
    </Card>
  )
}

function HeroSlide({ slide, active, onOpen }: {
  slide: SetupPreset
  active: boolean
  onOpen: (entry: SetupPreset) => void
}) {
  const install = slide.state === 'install_required'
  const specs = [
    ['Runtime', runtimeOf(slide)],
    ['Platforms', slide.marketplace?.platforms.join(' · ')],
    ['Binary', slide.marketplace?.binary],
  ]

  return (
    <div aria-hidden={!active} inert={!active}
      className={cn('col-start-1 row-start-1 flex flex-col gap-4 lg:flex-row lg:items-center lg:gap-6',
        active ? 'motion-safe:animate-in motion-safe:fade-in duration-300' : 'invisible')}>
      <div className="flex min-w-0 flex-1 items-center gap-4 sm:gap-6">
        <AgentIcon icon={slide.marketplace?.icon} size={80} />
        <div className="flex min-w-0 flex-1 flex-col">
          <p className="m-0 text-xs text-muted-foreground">Recommended for you</p>
          <h2 className="m-0 mt-1 break-words text-xl font-semibold tracking-tight sm:text-2xl">{titleOf(slide)}</h2>
          <p className="m-0 mt-2 line-clamp-2 max-w-prose text-sm leading-relaxed text-muted-foreground">{describeEntry(slide)}</p>
          <div className="flex flex-wrap gap-1.5 pt-3">
            {slide.marketplace?.tags.slice(0, MAX_TAGS).map(tag => <Badge key={tag} variant="secondary" className="font-mono">{tag}</Badge>)}
          </div>
          <div className="flex flex-wrap items-center gap-x-3 gap-y-2 pt-4">
            <Button type="button" size="sm" onClick={() => onOpen(slide)}>
              {install ? <Download /> : <ArrowUpRight />}
              {install ? 'Install' : 'View details'}
            </Button>
          </div>
        </div>
      </div>
      <dl className="m-0 shrink-0 divide-y border-t pt-1 lg:w-64 lg:border-t-0 lg:border-l lg:pt-0 lg:pl-6">
        {specs.filter(([, value]) => value).map(([label, value]) => (
          <div key={label} className="flex items-center justify-between gap-4 py-2.5">
            <dt className="shrink-0 text-xs text-muted-foreground">{label}</dt>
            <dd className="m-0 min-w-0 break-words text-right font-mono text-xs">{value}</dd>
          </div>
        ))}
      </dl>
    </div>
  )
}
