import { fontSlotCatalog } from '@/lib/design-system'

type FontFaceLoader = () => Promise<unknown>

// Per-weight @fontsource CSS must be imported with STATIC, literal specifiers so
// Vite can resolve and code-split them. The previous
// `import(/* @vite-ignore */ `@fontsource/${pkg}/${weight}.css`)` form emitted a
// bare module specifier the browser could not resolve at runtime
// ("Failed to resolve module specifier"), so every non-variable @fontsource face —
// including the UI default (Inter) and mono default (JetBrains) — silently
// failed to load and font selections appeared to do nothing.
const FONT_FACE_LOADERS: Record<string, FontFaceLoader> = {
  inter: () =>
    Promise.all([
      import('@fontsource/inter/400.css'),
      import('@fontsource/inter/500.css'),
      import('@fontsource/inter/600.css'),
      import('@fontsource/inter/700.css'),
    ]),
  'plus-jakarta-sans': () =>
    Promise.all([
      import('@fontsource/plus-jakarta-sans/400.css'),
      import('@fontsource/plus-jakarta-sans/500.css'),
      import('@fontsource/plus-jakarta-sans/600.css'),
      import('@fontsource/plus-jakarta-sans/700.css'),
    ]),
  jetbrains: () =>
    Promise.all([
      import('@fontsource/jetbrains-mono/400.css'),
      import('@fontsource/jetbrains-mono/500.css'),
      import('@fontsource/jetbrains-mono/600.css'),
    ]),
  'ibm-plex-mono': () =>
    Promise.all([
      import('@fontsource/ibm-plex-mono/400.css'),
      import('@fontsource/ibm-plex-mono/500.css'),
      import('@fontsource/ibm-plex-mono/600.css'),
    ]),
  'fira-code': async () => {
    await import('@fontsource-variable/fira-code')
  },
  'source-code-pro': () =>
    Promise.all([
      import('@fontsource/source-code-pro/400.css'),
      import('@fontsource/source-code-pro/500.css'),
      import('@fontsource/source-code-pro/600.css'),
    ]),
  'roboto-mono': () =>
    Promise.all([
      import('@fontsource/roboto-mono/400.css'),
      import('@fontsource/roboto-mono/500.css'),
      import('@fontsource/roboto-mono/600.css'),
    ]),
  'noto-sans-mono': () =>
    Promise.all([
      import('@fontsource/noto-sans-mono/400.css'),
      import('@fontsource/noto-sans-mono/500.css'),
      import('@fontsource/noto-sans-mono/600.css'),
    ]),
  'space-grotesk': async () => {
    await import('@fontsource-variable/space-grotesk')
  },
  geist: async () => {
    await import('@fontsource-variable/geist')
  },
  outfit: async () => {
    await import('@fontsource-variable/outfit')
  },
  'dm-sans': async () => {
    await import('@fontsource-variable/dm-sans')
  },
  'open-sans': async () => {
    await import('@fontsource-variable/open-sans')
  },
  roboto: async () => {
    await import('@fontsource-variable/roboto')
  },
  'source-serif': async () => {
    await import('@fontsource-variable/source-serif-4')
  },
  lora: async () => {
    await import('@fontsource-variable/lora')
  },
  merriweather: async () => {
    await import('@fontsource-variable/merriweather')
  },
  'crimson-pro': async () => {
    await import('@fontsource-variable/crimson-pro')
  },
}

const loadedFaceIds = new Set<string>()

export async function ensureFontFacePackagesLoaded(faceIds: string[]) {
  const pending = faceIds.filter((id) => id.length > 0 && !loadedFaceIds.has(id) && FONT_FACE_LOADERS[id])
  if (pending.length === 0) return

  await Promise.all(
    pending.map(async (id) => {
      await FONT_FACE_LOADERS[id]()
      loadedFaceIds.add(id)
    }),
  )
}

export async function loadDefaultManifestFontFaces() {
  const defaults = fontSlotCatalog().map((entry) => entry.default)
  await ensureFontFacePackagesLoaded(defaults)
}
