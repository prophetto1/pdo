import { execFileSync } from 'node:child_process'
import { createHash } from 'node:crypto'
import { lookup } from 'node:dns/promises'
import { mkdir, readFile, writeFile } from 'node:fs/promises'
import path from 'node:path'
import { setTimeout as delay } from 'node:timers/promises'
import { pathToFileURL } from 'node:url'
import { isDeepStrictEqual } from 'node:util'

const repositoryUrl = 'https://github.com/prophetto1/pdo'
const production = 'https://pdo101.pages.dev'
// The hosted development Pages preview is retired; only production is a valid site.
// The existing production deployment predates release.json. Cloudflare recorded this source revision.
const originalProductionRevision = '048a859b50b40b62a36669c5f90e4f00fce52fb3'
const privateReleaseBeforeCutover = "feedfd296fe0e3331332d3b3e18a7c93ae192e8c"
const fullSha = /^[0-9a-f]{40}$/

// Each reviewed note names its product commit. An optional third field marks a later
// commit that first documents it, so an intervening deployment keeps its correct credit.
const welcomeChatNoteCommit = 'de25b4cb5178942fe2871ab1cd6a46e8f3d22f38'
const releaseNotes = [
  ['2d7ecfd80791d054235dba45f4921ca9a03c2959', 'Chat drafts stay in place until delivery is confirmed.'],
  ['600364d10010f38039cbf0ba499688999edaa678', 'Opening AI settings from a conversation keeps the return path in the selected project.'],
  ['2dcc5dff5b3fee2b091d9a45cd945de61a616a68', 'Project Files distinguishes reference assets from the project working folder.'],
  ['1583e871bdff0433db38bb054ea80b032016c26a', 'Threads brings project conversations together in a browsable list.'],
  ['fe6f740e395d25c0868ea4f67ed433e7a849ba27', 'The project Skill Hub lets you browse and filter skill files and agent declarations.'],
  ['d63a512f7f6accfcd5f4db349e30f9924aea1952', 'Agent profiles show the saved role and the instructions your project access allows you to read.'],
  ['5cbe45df8be61ae7f119f4416525fa2b83e768b2', 'A conversation can display a browser tab supplied by its project runtime.'],
  ['e3469f8092c6cd53d94f37920f1638abfc2c30ac', 'On the hosted Files page, project editors can upload private reference files and project members can download them.'],
  ['35a08e81cc6651465fcc6981bc901fc16362a1e5', 'The first PDO owner can choose a password on the public sign-in page using a private activation link.'],
  ['c03cc88b4064a1898a4f61c694083192b1791db3', 'Account settings let you edit your profile, change your password and save a recovery key.'],
  ['8732b095e108cb04b90bf7e875f251462b507553', 'PDO keeps you signed in when Chrome blocks third-party cookies.'],
  ['e7f58303ce3f689f6a0ab56217cc14586ee951ef', 'Signed-out visitors see a welcome page with a Log in button.', welcomeChatNoteCommit],
  ['4ccaa9980d1fc242346e8681d86421a74c087599', "Ordinary message sending is enabled in the project's main chat.", welcomeChatNoteCommit],
]

// Public descriptions are derived from affected product files. Private commit text stays on GitHub.
const productAreas = [
  ['Personal account, profile and password recovery', /apps\/web\/src\/routes\/(?:account|recover-password)\.tsx|services\/api\/app\/auth\/(?:account_management|session_transport)\.py/],
  ['Home and project navigation', /apps\/web\/src\/(?:components\/(?:layout|navigation)\/|routes\/(?:home|org|project))|\/routes\/home_start\.py/i],
  ['Threads, messages and adjacent results', /apps\/web\/src\/(?:components\/(?:chat\/|workbench\/(?:SessionChat|AdjacentWork|ToolResult))|routes\/chat)|services\/api\/app\/(?:routes\/session_chats|runtime\/(?:agent_room_socket|chat_scope)|stores\/(?:messages|session_chats))/i],
  ['Project Files and document browsing', /apps\/web\/src\/(?:components\/library\/|routes\/(?:library|files))|services\/api\/app\/(?:routes\/(?:library|project_workspace)|scoped_file_tool)/i],
  ['Agent profiles, model selection and settings', /apps\/web\/src\/(?:components\/(?:agents|admin-ai|organization-settings)\/|routes\/agent)|services\/api\/app\/(?:routes\/agent_definitions|agent_execution_options)/i],
  ['Project skills and customizations', /apps\/web\/src\/.*(?:ProjectSkillHub|project-skill-inventory|AgentCustomizations)|services\/api\/app\/pdo_customizations/i],
  ['Browser tools and shared tabs', /apps\/web\/src\/.*(?:ThreadBrowser|SessionDockSurface)|services\/api\/app\/(?:.*\/)?(?:browser_[^/]+|thread_browser)\.py/i],
  ['Project tasks and boards', /apps\/web\/src\/(?:components|routes)\/.*(?:tasker|board)|services\/api\/app\/routes\/(?:tasks|boards)/i],
  ['Application hosting and release information', /^\.github\/workflows\/(?:pr-checks|deploy-)|^scripts\/deploy\/write-pages-release\.mjs$|^services\/api\/(?:fly\.[^/]+\.toml|Dockerfile)$/],
]

function git(repository, args) {
  return execFileSync('git', args, { cwd: repository, encoding: 'utf8', maxBuffer: 16 * 1024 * 1024 })
}

function entryPath(html) {
  const match = html.match(/<script\b[^>]*\bsrc=["'](\/assets\/[A-Za-z0-9_.-]+\.js)["']/i)
  if (!match) throw new Error('The built website has no Vite application entry.')
  return match[1]
}

function sha256(contents) {
  return createHash('sha256').update(contents).digest('hex')
}

function listItems(items) {
  return items.map(item => `<li>${item}</li>`).join('\n')
}

function releaseHtml(release) {
  const short = release.revision.slice(0, 8)
  const changesLink = release.previousRevision
    ? `${repositoryUrl}/compare/${release.previousRevision}...${release.revision}`
    : `${repositoryUrl}/commit/${release.revision}`
  const areas = listItems(release.areas)
  const notes = listItems(release.highlights)
  const earlier = release.previouslyAvailable
  const earlierSection = earlier
    ? `<h2>Already available in version <a href="${repositoryUrl}/commit/${earlier.revision}"><code>${earlier.revision.slice(0, 8)}</code></a></h2><ul>${listItems(earlier.highlights)}</ul>`
    : ''
  const areaHeading = release.previousRevision ? 'Updated areas' : 'Included areas'
  return `<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width,initial-scale=1">
  <meta name="pdo-release" content="${release.revision}">
  <title>Release notes · Product Development Operations</title>
  <link rel="icon" href="/favicon.svg">
  <style>
    :root { color-scheme: light dark; font: 100%/1.55 system-ui, sans-serif; }
    body { margin: 0; }
    main { max-width: 42rem; margin: auto; padding: 3rem 1.5rem; }
    h1 { margin: 2.5rem 0 .25rem; font-size: 2.25rem; line-height: 1.1; }
    h2 { margin: 2rem 0 .5rem; font-size: 1.25rem; }
    ul { padding-inline-start: 1.4rem; } li { margin-block: .35rem; }
    a { color: LinkText; text-underline-offset: .18em; }
    code { overflow-wrap: anywhere; } time { white-space: nowrap; }
  </style>
</head>
<body><main>
  <nav aria-label="Application"><a href="/">Return to PDO</a></nav>
  <h1>Release notes</h1>
  <p>Version <a href="${repositoryUrl}/commit/${release.revision}"><code>${short}</code></a> · committed <time datetime="${release.committedAt}">${release.committedAt.slice(0, 10)}</time></p>
  ${notes ? `<h2>What changed</h2><ul>${notes}</ul>` : ''}
  ${earlierSection}
  ${areas ? `<h2>${areaHeading}</h2><ul>${areas}</ul>` : ''}
  <p><a href="${changesLink}">View the code changes on GitHub</a></p>
</main></body>
</html>
`
}

export async function writeRelease({ repository, dist, revision, previousRevision }) {
  if (!fullSha.test(revision) || git(repository, ['rev-parse', 'HEAD']).trim() !== revision) {
    throw new Error('The build checkout must match the full release revision.')
  }
  let files
  if (previousRevision !== null) {
    if (!fullSha.test(previousRevision)) throw new Error('Invalid previous release revision.')
    git(repository, ['merge-base', '--is-ancestor', previousRevision, revision])
    files = git(repository, ['diff', '--no-renames', '--name-only', '-z', previousRevision, revision, '--'])
  } else {
    files = git(repository, ['ls-tree', '-r', '--name-only', '-z', revision])
  }
  const paths = files.split('\0')
  const range = previousRevision ? `${previousRevision}..${revision}` : revision
  const included = new Set(git(repository, ['rev-list', range]).trim().split('\n'))
  const highlights = []
  const earlierHighlights = []
  for (const [productCommit, note, publicationCommit] of releaseNotes) {
    if (included.has(productCommit)) {
      highlights.push(note)
    } else if (previousRevision && publicationCommit && included.has(publicationCommit)) {
      git(repository, ['merge-base', '--is-ancestor', productCommit, previousRevision])
      earlierHighlights.push(note)
    }
  }
  const entry = entryPath(await readFile(path.join(dist, 'index.html'), 'utf8'))
  const release = {
    revision,
    previousRevision,
    committedAt: new Date(git(repository, ['show', '-s', '--format=%cI', revision]).trim()).toISOString(),
    highlights,
    previouslyAvailable: earlierHighlights.length
      ? { revision: previousRevision, highlights: earlierHighlights }
      : null,
    areas: productAreas.filter(([, pattern]) => paths.some(file => pattern.test(file))).map(([area]) => area),
    entry,
    entrySha256: sha256(await readFile(path.join(dist, entry.slice(1)))),
  }
  await mkdir(path.join(dist, 'releases'), { recursive: true })
  await writeFile(path.join(dist, 'releases', 'index.html'), releaseHtml(release))
  await writeFile(path.join(dist, 'release.json'), JSON.stringify(release, null, 2) + '\n')
  return release
}

function request(site, pathname, fetchImpl = fetch) {
  const url = new URL(pathname, site)
  url.searchParams.set('release-check', String(Date.now()))
  return fetchImpl(url, { cache: 'no-store', redirect: 'error', signal: AbortSignal.timeout(30_000) })
}

export async function previousRevisionAt(site, revision, fetchImpl = fetch) {
  const response = await request(site, '/release.json', fetchImpl)
  // Cloudflare handles a missing static file with the SPA document on the original deployment.
  const initial = site === production ? originalProductionRevision : null
  if (response.status === 404) return initial
  if (!response.ok) throw new Error(`Reading the current release returned HTTP ${response.status}.`)
  if (response.headers.get('content-type')?.includes('text/html')) {
    entryPath(await response.text())
    return initial
  }
  const receipt = await response.json()
  if (!fullSha.test(receipt.revision)) throw new Error('The public release receipt has an invalid revision.')
  return receipt.revision === revision ? receipt.previousRevision : receipt.revision
}

export async function verifyPagesApiOrigin(origin, { resolveHost = lookup, fetchImpl = fetch } = {}) {
  const api = new URL(origin)
  if (api.protocol !== 'https:' || api.href !== api.origin + '/') {
    throw new Error('VITE_PDO_API_ORIGIN must be an HTTPS origin.')
  }
  const health = new URL('/healthz', api)
  // Allow a sleeping API to wake. The workflow also bounds the entire step, including DNS.
  const signal = AbortSignal.timeout(60_000)
  await resolveHost(api.hostname)
  const response = await fetchImpl(health, { redirect: 'manual', cache: 'no-store', signal })
  await response.body?.cancel()
  if (response.status !== 200) throw new Error(`${health.href} returned HTTP ${response.status}. Expected 200.`)
}

export async function verifyPublicRelease(site, expected, fetchImpl = fetch) {
  const get = async pathname => {
    const response = await request(site, pathname, fetchImpl)
    if (!response.ok) throw new Error(`${pathname} returned HTTP ${response.status}.`)
    return response
  }
  const live = await (await get('/release.json')).json()
  if (!isDeepStrictEqual(live, expected)) throw new Error('The public release receipt differs from this build.')
  const page = await (await get('/releases/')).text()
  if (!page.includes(`<meta name="pdo-release" content="${expected.revision}">`)) {
    throw new Error('The public release page has a different version.')
  }
  const html = await (await get('/')).text()
  if (entryPath(html) !== expected.entry) throw new Error('The public app is loading a different entry script.')
  const entry = await (await get(expected.entry)).arrayBuffer()
  if (sha256(Buffer.from(entry)) !== expected.entrySha256) throw new Error('The public app bundle differs from the local build.')
}

async function main(command) {
  if (command === 'check-api') {
    const origin = process.env.VITE_PDO_API_ORIGIN
    await verifyPagesApiOrigin(origin)
    console.log(`DNS resolved and GET /healthz returned HTTP 200 for ${origin}.`)
    return
  }
  const site = process.env.PDO_PAGES_ORIGIN
  if (site !== production) throw new Error('Select the configured PDO production Pages origin.')
  const revision = process.env.GITHUB_SHA
  const repository = process.cwd()
  const dist = path.join(repository, 'apps/web/dist')
  if (command === 'build') {
    const observedRevision = await previousRevisionAt(site, revision)
    const previousRevision = observedRevision === privateReleaseBeforeCutover ? null : observedRevision
    await writeRelease({ repository, dist, revision, previousRevision })
    return
  }
  if (command !== 'verify') throw new Error('Expected build, check-api or verify.')
  const expected = JSON.parse(await readFile(path.join(dist, 'release.json'), 'utf8'))
  if (!fullSha.test(revision) || expected.revision !== revision) throw new Error('The release artifact has a different Git revision.')
  for (let attempt = 1; ; attempt++) {
    try {
      await verifyPublicRelease(site, expected)
      console.log(`Verified ${site}/releases/ and its application bundle at ${revision}.`)
      return
    } catch (error) {
      if (attempt === 12) throw error
      console.log(`Waiting for the Pages deployment (${attempt}/12). ${error.message}`)
      await delay(5000)
    }
  }
}

if (process.argv[1] && pathToFileURL(path.resolve(process.argv[1])).href === import.meta.url) {
  await main(process.argv[2])
}
