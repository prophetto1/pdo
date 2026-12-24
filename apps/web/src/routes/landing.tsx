import { useEffect, useState, type ReactNode } from 'react'
import { Link, Navigate } from 'react-router'

import { useAuth } from '@/components/auth/AuthProvider'
import { APP_ROUTES } from '@/lib/app-routes'
import { authRedirectDestination } from '@/lib/auth-redirects'
import './landing.css'

type Page =
  | 'org'
  | 'orgPick'
  | 'orgAccount'
  | 'project'
  | 'roster'
  | 'gallery'
  | 'profile'
  | 'running'
  | 'thread'
  | 'surface'
  | 1
  | 2
  | 3
  | 4
  | 5
  | 6
  | 7

type Mode = 'first' | 'next' | 'saved'
type Beat = 'setup' | 'agent' | 'reply'
type TraceTab = 'record' | 'storage'

type Setup = {
  provider: string
  model: string
  harness: string
  account: string
}

type Draft = Setup & {
  name: string
  handle: string
  role: string
  instructions: string
  permissions: boolean[]
  memory: string
}

type Agent = Draft & {
  published: boolean
  messages: string[]
}

const STEPS: readonly { n: string; beat: Beat; title: string; body: string }[] = [
  { n: '01', beat: 'setup', title: 'Save a setup.', body: 'Organization AI keeps the model and harness together.' },
  { n: '02', beat: 'agent', title: 'Define the agent.', body: 'Name, role, resources, and memory stay with that agent.' },
  { n: '03', beat: 'reply', title: 'Get the reply.', body: 'Run locally, then send from the original thread.' },
]

const WIZARD = [
  'Model provider',
  'Harness and account',
  'Name your agent',
  'Role and instructions',
  'Capabilities and resources',
  'Memory and continuity',
  'Review and create',
] as const

const ROLES = ['Worker', 'Manager', 'Principal'] as const
const RESOURCES = ['Review checklist', 'Read project files', 'Search knowledge', 'Project notes'] as const
const RESOURCE_KINDS = ['Skill', 'Read-only tool', 'Project knowledge', 'Resource'] as const
const ACCOUNTS = ['Use approved connection', 'Defer until first run'] as const
const MEMORIES = ['Private continuity', 'Current thread only'] as const
const MODELS: Record<string, readonly string[]> = {
  OpenAI: ['gpt-5.4', 'gpt-5-mini'],
  xAI: ['Grok · profile default'],
  'Approved model profile': ['Astra'],
  Anthropic: ['Sonnet', 'Haiku'],
}
const HARNESSES: Record<string, readonly string[]> = {
  OpenAI: ['Codex', 'Hermes', 'PDO Harness'],
  xAI: ['Grok Build'],
  'Approved model profile': ['Grok Build'],
  Anthropic: ['Claude Code', 'Hermes'],
}
const PROVIDERS = Object.keys(MODELS)
const ORG_RAIL = ['Home', 'Projects', 'AI', 'Integrations', 'Settings'] as const
const PROJECT_RAIL = ['File Explorer', 'Project Files', 'Threads', 'Routines', 'Issues', 'Knowledge', 'Agents', 'Skills'] as const

const SETUP: Setup = {
  provider: 'OpenAI',
  model: 'gpt-5.4',
  harness: 'Codex',
  account: 'Use approved connection',
}

function emptyDraft(index = 0): Draft {
  return {
    ...SETUP,
    name: ['Astra', 'Max', 'Sol'][index] || `Agent ${index + 1}`,
    handle: ['astra', 'max', 'sol'][index] || `agent-${index + 1}`,
    role: index === 0 ? 'Manager' : 'Worker',
    instructions: index === 0
      ? 'Review the launch checklist. Flag anything that needs a decision.'
      : 'Check the proposed changes and report the evidence.',
    permissions: [true, true, false, false],
    memory: index === 1 ? 'Current thread only' : 'Private continuity',
  }
}

function savedAgent(): Agent {
  return { ...emptyDraft(), published: true, messages: [] }
}

function beatFor(page: Page): Beat {
  if (page === 'org' || page === 'orgPick' || page === 'orgAccount' || page === 'project') return 'setup'
  if (page === 'thread' || page === 'running') return 'reply'
  return 'agent'
}

function orgScope(page: Page, rail: string) {
  if (page === 'surface') return rail === 'Home' || rail === 'Projects' || rail === 'AI' || rail === 'Integrations' || rail === 'Settings'
  return page === 'org' || page === 'orgPick' || page === 'orgAccount' || page === 'project'
}

function OpeningLanding() {
  const [mode, setMode] = useState<Mode>('saved')
  const [page, setPage] = useState<Page>('profile')
  const [setup, setSetup] = useState<Setup | null>(SETUP)
  const [project, setProject] = useState('Website Launch')
  const [projectDraft, setProjectDraft] = useState('Website Launch')
  const [draft, setDraft] = useState<Draft>(emptyDraft)
  const [agent, setAgent] = useState<Agent | null>(savedAgent)
  const [phase, setPhase] = useState('')
  const [message, setMessage] = useState('Please confirm you can see this thread.')
  const [error, setError] = useState('')
  const [traceTab, setTraceTab] = useState<TraceTab>('record')
  const [railPick, setRailPick] = useState('Agents')
  const [running, setRunning] = useState(false)
  const beat = beatFor(page)
  const inOrg = orgScope(page, railPick)

  useEffect(() => {
    if (page !== 'running') return
    setRunning(true)
    setPhase('Checking the local runner…')
    const bind = window.setTimeout(() => setPhase('Binding the exact session…'), 480)
    const ready = window.setTimeout(() => {
      setPhase('')
      setPage('thread')
      setRailPick('Threads')
    }, 1100)
    return () => {
      window.clearTimeout(bind)
      window.clearTimeout(ready)
    }
  }, [page])

  function start(next: Mode) {
    setMode(next)
    setError('')
    setPhase('')
    setTraceTab('record')
    setMessage('Please confirm you can see this thread.')
    setProjectDraft('Website Launch')
    setRunning(false)
    if (next === 'first') {
      setPage('org')
      setSetup(null)
      setProject('')
      setDraft(emptyDraft())
      setAgent(null)
      setRailPick('Home')
      return
    }
    setSetup(SETUP)
    setProject('Website Launch')
    setDraft(emptyDraft())
    setAgent(savedAgent())
    if (next === 'next') {
      setPage('roster')
      setRailPick('Agents')
      return
    }
    setPage('profile')
    setRailPick('Agents')
  }

  function go(next: Page, rail?: string) {
    setError('')
    setPage(next)
    if (rail) setRailPick(rail)
    else if (next === 'org') setRailPick('Home')
    else if (next === 'project') setRailPick('Projects')
    else if (next === 'orgPick' || next === 'orgAccount') setRailPick('AI')
    else if (next === 'thread' || next === 'running') setRailPick('Threads')
    else if (next !== 'surface') setRailPick('Agents')
  }

  function openBeat(next: Beat) {
    if (next === 'setup') go(setup ? 'orgAccount' : 'org')
    else if (next === 'agent') go(agent ? 'profile' : project ? 'roster' : setup ? 'project' : 'orgPick')
    else go(agent?.published ? (agent.messages.length || running ? 'thread' : 'profile') : agent ? 'profile' : project ? 'roster' : 'org')
    document.getElementById('landing-workspace')?.scrollIntoView({ behavior: 'smooth', block: 'start' })
  }

  function patchDraft(next: Partial<Draft>) {
    setDraft((current) => ({ ...current, ...next }))
  }

  function changeProvider(provider: string) {
    patchDraft({
      provider,
      model: MODELS[provider][0],
      harness: HARNESSES[provider][0],
    })
  }

  function saveSetup() {
    setSetup({
      provider: draft.provider,
      model: draft.model,
      harness: draft.harness,
      account: draft.account,
    })
    go('project')
  }

  function createProject() {
    const name = projectDraft.trim()
    if (!name) {
      setError('Enter a project name.')
      return
    }
    setProject(name)
    go('roster')
  }

  function startAgent() {
    setDraft({
      ...emptyDraft(agent ? 1 : 0),
      ...(setup ?? SETUP),
    })
    go(setup ? 'gallery' : 1)
  }

  function advanceWizard() {
    if (typeof page !== 'number') return
    if (page >= 3 && (!draft.name.trim() || !/^[a-z][a-z0-9-]{1,25}$/.test(draft.handle))) {
      setError('Enter a display name and a handle of 2–26 lowercase letters, digits or hyphens, starting with a letter.')
      return
    }
    if (page >= 4 && !draft.instructions.trim()) {
      setError('Add instructions for the agent.')
      return
    }
    if (page === 2) {
      setSetup({
        provider: draft.provider,
        model: draft.model,
        harness: draft.harness,
        account: draft.account,
      })
    }
    if (page < 7) {
      go((page + 1) as Page)
      return
    }
    setAgent({ ...draft, published: false, messages: [] })
    go('profile')
  }

  function sendMessage() {
    if (!agent) return
    const text = message.trim()
    if (!text) {
      setError('Enter a message first.')
      return
    }
    setAgent({ ...agent, messages: [text] })
    setMessage('')
  }

  const rail = inOrg ? ORG_RAIL : PROJECT_RAIL
  const activeRail = railPick
  const setupCount = setup ? 1 : 0
  const agentCount = agent ? 1 : 0
  const runningCount = running || page === 'running' || page === 'thread' ? 1 : 0
  const replyCount = agent?.messages.length ?? 0

  return (
    <main className="pdo-landing pdo-landing-opening">
      <div className="pdo-landing-inner">
        <header className="pdo-landing-nav">
          <a className="pdo-landing-brand" href="#landing-title">
            <img className="pdo-landing-mark" src="/favicon.svg" alt="" width={28} height={28} />
            <span className="pdo-landing-wordmark">PDO</span>
          </a>
          <Link className="pdo-landing-login" to={APP_ROUTES.login}>
            Log in
          </Link>
        </header>

        <section className="pdo-landing-hero">
          <div>
            <h1 id="landing-title" className="pdo-landing-display">
              <span className="pdo-landing-line">Your project can</span>{' '}
              <span className="pdo-landing-line">
                have{' '}
                <button className="pdo-landing-markword" type="button" onClick={() => openBeat('agent')}>
                  agents
                </button>
              </span>{' '}
              <span className="pdo-landing-line">on its team.</span>
            </h1>
            <p className="pdo-landing-sub">
              Named agents with their own memory and their own job work your project’s threads and
              files alongside the people on it, with every step on the record.
            </p>
            <p className="pdo-landing-caption">
              Open the workspace below. Save a setup, define the agent, then get the reply in the original thread.
            </p>
            <div className="pdo-landing-cta">
              <Link className="pdo-landing-button" to={APP_ROUTES.signup}>
                Create account
              </Link>
            </div>
          </div>
          <div className="pdo-landing-steps">
            {STEPS.map((step) => (
              <button
                key={step.n}
                className={`pdo-landing-step${beat === step.beat ? ' is-on' : ''}`}
                type="button"
                onClick={() => openBeat(step.beat)}
              >
                <span className="pdo-landing-n">{step.n}</span>
                <strong>{step.title}</strong>
                <span>{step.body}</span>
              </button>
            ))}
          </div>
        </section>

        <section className="pdo-landing-stage" id="landing-workspace" aria-label="Agent Builder preview">
          <div className="pdo-landing-stagebar">
            <div className="pdo-landing-modes" role="group" aria-label="Choose a starting point">
              {([
                ['first', 'First agent'],
                ['next', 'Next agent'],
                ['saved', 'Saved profile'],
              ] as const).map(([id, label]) => (
                <button
                  key={id}
                  className={mode === id ? 'is-on' : undefined}
                  type="button"
                  aria-pressed={mode === id}
                  onClick={() => start(id)}
                >
                  {label}
                </button>
              ))}
            </div>
            <button className="pdo-landing-reset" type="button" onClick={() => start(mode)}>
              Reset preview
            </button>
          </div>
          <div className="pdo-landing-builder">
            <aside className="pdo-landing-rail">
              <div className="pdo-landing-tenant">
                <span>N</span>
                <div>
                  <b>Northwind Studio</b>
                  <small>{inOrg ? 'Organization' : project || 'Website Launch'}</small>
                </div>
              </div>
              <div className="pdo-landing-scope">
                <button className={inOrg ? 'is-on' : undefined} type="button" onClick={() => go(setup ? 'orgAccount' : 'org', 'Home')}>
                  Organization
                </button>
                <button className={!inOrg ? 'is-on' : undefined} type="button" onClick={() => go(project ? (agent ? 'profile' : 'roster') : 'project', project ? 'Agents' : 'Projects')}>
                  Project
                </button>
              </div>
              {rail.map((label) => (
                <button
                  key={label}
                  className={activeRail === label ? 'is-on' : undefined}
                  type="button"
                  onClick={() => {
                    if (label === 'Home') go('org', 'Home')
                    else if (label === 'Projects') go(project ? 'roster' : 'project', project ? 'Agents' : 'Projects')
                    else if (label === 'AI') go(setup ? 'orgAccount' : 'orgPick', 'AI')
                    else if (label === 'Agents') go(agent ? 'profile' : project ? 'roster' : 'org', 'Agents')
                    else if (label === 'Threads') go(agent?.published ? 'thread' : agent ? 'profile' : project ? 'roster' : 'org', agent?.published ? 'Threads' : 'Agents')
                    else go('surface', label)
                  }}
                >
                  {label}
                </button>
              ))}
              <p className="pdo-landing-railend">
                <b>{inOrg ? 'Organization' : 'Project workspace'}</b>
                Owner · sample account
              </p>
            </aside>

            <div className="pdo-landing-canvas">
              <div className="pdo-landing-crumbrow">
                <p className="pdo-landing-crumb">
                  Northwind Studio
                  {project && !inOrg ? ` / ${project}` : ''}
                  {' / '}
                  <strong>{activeRail}</strong>
                </p>
                <span className="pdo-landing-live">Local runner connected · demo</span>
              </div>
              {page === 'org' ? (
                <PreviewScreen kicker="Organization / Home" title="Northwind Studio" body="Start with the connection your team can share. You can also create a project first.">
                  <dl className="pdo-landing-facts">
                    <div><dt>Reusable setups</dt><dd>{setup ? '1 saved' : 'None'}</dd></div>
                    <div><dt>Projects</dt><dd>{project || 'None'}</dd></div>
                    <div><dt>Named agents</dt><dd>{agent ? agent.name : 'None'}</dd></div>
                  </dl>
                  <div className="pdo-landing-actions">
                    <button type="button" onClick={() => go('project')}>Projects · set up later</button>
                    <button className="is-primary" type="button" onClick={() => go('orgPick')}>Open Organization AI →</button>
                  </div>
                </PreviewScreen>
              ) : null}
              {page === 'orgPick' ? (
                <PreviewScreen kicker="Organization AI" title="Choose a model setup" body="A model and harness can be shared without sharing an agent’s identity.">
                  <SetupFields draft={draft} onProvider={changeProvider} onChange={patchDraft} />
                  <div className="pdo-landing-actions">
                    <button type="button" onClick={() => go('org')}>← Back</button>
                    <button className="is-primary" type="button" onClick={() => go('orgAccount')}>Continue →</button>
                  </div>
                </PreviewScreen>
              ) : null}
              {page === 'orgAccount' ? (
                <PreviewScreen kicker="Organization AI" title="Confirm the account" body="Share one approved combination with the project. Sign-in is simulated.">
                  <dl className="pdo-landing-facts">
                    <div><dt>Model</dt><dd>{draft.model}</dd></div>
                    <div><dt>Harness</dt><dd>{draft.harness}</dd></div>
                    <div><dt>Source</dt><dd>{draft.provider}</dd></div>
                  </dl>
                  <label className="pdo-landing-field">
                    Account
                    <select value={draft.account} onChange={(event) => patchDraft({ account: event.target.value })}>
                      {ACCOUNTS.map((account) => <option key={account}>{account}</option>)}
                    </select>
                  </label>
                  <p className="pdo-landing-note">The organization owner manages credentials. A deferred account can be saved. It must be connected before a billable run.</p>
                  <div className="pdo-landing-actions">
                    <button type="button" onClick={() => go('orgPick')}>← Back</button>
                    <button className="is-primary" type="button" onClick={saveSetup}>Save setup →</button>
                  </div>
                </PreviewScreen>
              ) : null}
              {page === 'project' ? (
                <PreviewScreen kicker="Project" title="Create a project" body="A project can exist before its first agent. Confirm the project that will own the thread.">
                  <label className="pdo-landing-field">
                    Project name
                    <input value={projectDraft} maxLength={35} onChange={(event) => setProjectDraft(event.target.value)} />
                  </label>
                  <p className="pdo-landing-note">{setup ? 'The saved setup will be offered to this project.' : 'There is no setup yet. As owner you can add one from New agent.'}</p>
                  {error ? <p className="pdo-landing-warn">{error}</p> : null}
                  <div className="pdo-landing-actions">
                    <button type="button" onClick={() => go('org')}>← Organization</button>
                    <button className="is-primary" type="button" onClick={createProject}>Create project →</button>
                  </div>
                </PreviewScreen>
              ) : null}
              {page === 'roster' ? (
                <PreviewScreen kicker={`Project · ${project}`} title="Agents" body="Create one agent at a time. Reuse a setup without sharing history.">
                  {agent ? (
                    <button className="pdo-landing-agent" type="button" onClick={() => go('profile')}>
                      <span>{agent.name[0]}</span>
                      <span>
                        <strong>{agent.name}</strong>
                        <em>{agent.harness} · {agent.model} · {agent.memory}</em>
                      </span>
                      <b>{agent.published ? 'Eligible' : 'Draft'}</b>
                    </button>
                  ) : (
                    <div className="pdo-landing-empty">
                      <h3>No agents yet</h3>
                      <p>Choose a setup, name your agent and give it a role.</p>
                    </div>
                  )}
                  <div className="pdo-landing-actions">
                    <span />
                    <button className="is-primary" type="button" onClick={startAgent}>New agent →</button>
                  </div>
                </PreviewScreen>
              ) : null}
              {page === 'gallery' ? (
                <PreviewScreen kicker="Project agents" title="Choose a setup" body="The saved choice stays here after you go back. Only eligible configurations can run.">
                  {setup ? (
                    <button className="pdo-landing-choice is-on" type="button" onClick={() => go(1)}>
                      Setup 01 · {setup.provider} / {setup.model} / {setup.harness} →
                    </button>
                  ) : (
                    <p className="pdo-landing-note">No shared setup yet. This example lets the organization owner add one.</p>
                  )}
                  <div className="pdo-landing-actions">
                    <button type="button" onClick={() => go('roster')}>Cancel</button>
                    <button type="button" onClick={() => go(1)}>{setup ? 'Configure another setup' : 'Configure a setup →'}</button>
                  </div>
                </PreviewScreen>
              ) : null}
              {typeof page === 'number' ? (
                <PreviewScreen
                  kicker={`Step ${page} of 7 · New agent`}
                  title={WIZARD[page - 1]}
                  body={[
                    'Choose a provider, model and eligible harness together.',
                    'Confirm this setup or defer account sign-in.',
                    'Give the agent a durable name inside this project.',
                    'A role describes the work. Permissions come from separate grants.',
                    'Choose from the resources this project can offer.',
                    'The identity remains stable when you switch sessions.',
                    'Revisit any step before saving this definition.',
                  ][page - 1]}
                >
                  <div className="pdo-landing-wizard" role="tablist" aria-label="Agent definition steps">
                    {WIZARD.map((label, index) => (
                      <button
                        key={label}
                        className={page === index + 1 ? 'is-on' : index + 1 < page ? 'is-past' : undefined}
                        type="button"
                        onClick={() => go((index + 1) as Page)}
                      >
                        {index + 1}
                      </button>
                    ))}
                  </div>
                  {page === 1 ? <SetupFields draft={draft} onProvider={changeProvider} onChange={patchDraft} /> : null}
                  {page === 2 ? (
                    <>
                      <dl className="pdo-landing-facts">
                        <div><dt>Model</dt><dd>{draft.model}</dd></div>
                        <div><dt>Harness</dt><dd>{draft.harness}</dd></div>
                        <div><dt>Source</dt><dd>{draft.provider}</dd></div>
                      </dl>
                      <label className="pdo-landing-field">
                        Account
                        <select value={draft.account} onChange={(event) => patchDraft({ account: event.target.value })}>
                          {ACCOUNTS.map((account) => <option key={account}>{account}</option>)}
                        </select>
                      </label>
                    </>
                  ) : null}
                  {page === 3 ? (
                    <div className="pdo-landing-fields">
                      <label className="pdo-landing-field">
                        Display name
                        <input value={draft.name} maxLength={26} onChange={(event) => patchDraft({ name: event.target.value })} />
                      </label>
                      <label className="pdo-landing-field">
                        Project handle
                        <input value={draft.handle} maxLength={26} onChange={(event) => patchDraft({ handle: event.target.value })} />
                      </label>
                    </div>
                  ) : null}
                  {page === 4 ? (
                    <>
                      <label className="pdo-landing-field">
                        Role
                        <select value={draft.role} onChange={(event) => patchDraft({ role: event.target.value })}>
                          {ROLES.map((role) => <option key={role}>{role}</option>)}
                        </select>
                      </label>
                      <label className="pdo-landing-field">
                        Instructions
                        <textarea value={draft.instructions} maxLength={240} onChange={(event) => patchDraft({ instructions: event.target.value })} />
                      </label>
                    </>
                  ) : null}
                  {page === 5 ? (
                    <div className="pdo-landing-checks">
                      {RESOURCES.map((resource, index) => (
                        <label key={resource} className="pdo-landing-check">
                          <input
                            type="checkbox"
                            checked={draft.permissions[index]}
                            onChange={(event) => {
                              const permissions = [...draft.permissions]
                              permissions[index] = event.target.checked
                              patchDraft({ permissions })
                            }}
                          />
                          <span>
                            <b>{resource}</b>
                            <small>{RESOURCE_KINDS[index]}</small>
                          </span>
                        </label>
                      ))}
                    </div>
                  ) : null}
                  {page === 6 ? (
                    <>
                      <label className="pdo-landing-field">
                        Memory policy
                        <select value={draft.memory} onChange={(event) => patchDraft({ memory: event.target.value })}>
                          {MEMORIES.map((memory) => <option key={memory}>{memory}</option>)}
                        </select>
                      </label>
                      <dl className="pdo-landing-facts">
                        <div><dt>Private history</dt><dd>Unique to this agent</dd></div>
                        <div><dt>Project memory</dt><dd>Read if explicitly granted</dd></div>
                        <div><dt>Publishing</dt><dd>Human review</dd></div>
                        <div><dt>Presence</dt><dd>One active session</dd></div>
                      </dl>
                    </>
                  ) : null}
                  {page === 7 ? <AgentSummary draft={draft} /> : null}
                  {error ? <p className="pdo-landing-warn">{error}</p> : null}
                  <div className="pdo-landing-actions">
                    <button type="button" onClick={() => go(page === 1 ? 'gallery' : ((page - 1) as Page))}>← Back</button>
                    <button className="is-primary" type="button" onClick={advanceWizard}>
                      {page === 7 ? 'Create agent' : page === 2 ? 'Confirm setup →' : 'Continue →'}
                    </button>
                  </div>
                </PreviewScreen>
              ) : null}
              {page === 'profile' && agent ? (
                <PreviewScreen kicker="Agent profile" title={agent.name} body={`@${agent.handle} · Agent 01 · revision 1`}>
                  <p className="pdo-landing-screencap">A named agent keeps its own setup, role, and memory.</p>
                  <AgentSummary draft={agent} />
                  {!agent.published ? (
                    <>
                      <p className="pdo-landing-note">Saved as a draft. Approve this exact revision before a local or cloud run.</p>
                      <div className="pdo-landing-actions">
                        <button type="button" onClick={() => go('roster')}>Save for later</button>
                        <button className="is-primary" type="button" onClick={() => setAgent({ ...agent, published: true })}>Publish revision →</button>
                      </div>
                    </>
                  ) : agent.account.startsWith('Defer') ? (
                    <>
                      <p className="pdo-landing-warn">This definition is saved. Connect the selected account before starting a run.</p>
                      <div className="pdo-landing-actions">
                        <button type="button" onClick={() => go('roster')}>← Roster</button>
                        <button className="is-primary" type="button" onClick={() => setAgent({ ...agent, account: 'Use approved connection' })}>Connect example account</button>
                      </div>
                    </>
                  ) : (
                    <>
                      <label className="pdo-landing-field">
                        Run location
                        <select defaultValue="Local · this PC">
                          <option>Local · this PC</option>
                          <option>Cloud · hosted</option>
                        </select>
                      </label>
                      <div className="pdo-landing-actions">
                        <span className="pdo-landing-note">Thread · Launch review · hcom · background</span>
                        <button className="is-primary" type="button" onClick={() => go('running')}>Run locally</button>
                      </div>
                    </>
                  )}
                </PreviewScreen>
              ) : null}
              {page === 'running' ? (
                <PreviewScreen kicker="Attempt 01" title={phase || 'Checking the local runner…'} body="Your existing profile and thread stay open while the execution target is verified.">
                  <p className="pdo-landing-note">A process can report listening before the session is bound. Sending is held until verification.</p>
                  <div className="pdo-landing-actions">
                    <span />
                    <button type="button" onClick={() => { setRunning(false); go('profile') }}>Cancel start</button>
                  </div>
                </PreviewScreen>
              ) : null}
              {page === 'thread' && agent ? (
                <PreviewScreen kicker="Threads · Launch review" title={`${agent.name} is connected`} body={`Local · this PC · ${agent.harness} · ${agent.model}`}>
                  <p className="pdo-landing-screencap">The reply comes back in the original thread.</p>
                  {agent.messages.length ? (
                    <>
                      <div className="pdo-landing-bubble">
                        <small>You</small>
                        <span>{agent.messages[agent.messages.length - 1]}</span>
                      </div>
                      <p className="pdo-landing-reply">{agent.name} · Example reply: I received your request in this thread.</p>
                    </>
                  ) : (
                    <div className="pdo-landing-empty">
                      <h3>Ready · simulated</h3>
                      <p>Session verified. Send a message to see the handoff.</p>
                    </div>
                  )}
                  {!agent.messages.length ? (
                    <label className="pdo-landing-field">
                      Message
                      <textarea value={message} maxLength={180} onChange={(event) => setMessage(event.target.value)} />
                    </label>
                  ) : null}
                  {error ? <p className="pdo-landing-warn">{error}</p> : null}
                  <div className="pdo-landing-actions">
                    <button type="button" onClick={() => { setRunning(false); go('profile') }}>Stop session</button>
                    {agent.messages.length ? (
                      <button type="button" onClick={() => go('roster')}>Back to Agents</button>
                    ) : (
                      <button className="is-primary" type="button" onClick={sendMessage}>Send message →</button>
                    )}
                  </div>
                </PreviewScreen>
              ) : null}
              {page === 'surface' ? (
                <PreviewScreen kicker={inOrg ? 'Organization' : `Project · ${project || 'Website Launch'}`} title={railPick} body="This surface stays in the workspace while the agent is defined and run.">
                  <div className="pdo-landing-empty">
                    <h3>{railPick}</h3>
                    <p>{railPick === 'File Explorer' || railPick === 'Project Files' ? 'Project material stays here for the people and agents on the team.' : 'Open Agents or Threads to continue the local reply path.'}</p>
                  </div>
                </PreviewScreen>
              ) : null}
            </div>

            <aside className="pdo-landing-trace" aria-live="polite">
              <div className="pdo-landing-trace-tabs">
                <button className={traceTab === 'record' ? 'is-on' : undefined} type="button" onClick={() => setTraceTab('record')}>Run record</button>
                <button className={traceTab === 'storage' ? 'is-on' : undefined} type="button" onClick={() => setTraceTab('storage')}>Cloud storage</button>
              </div>
              <div className="pdo-landing-counters">
                <div><b>{setupCount}</b><span>Setups</span></div>
                <div><b>{agentCount}</b><span>Agents</span></div>
                <div><b>{runningCount}</b><span>Running</span></div>
              </div>
              {traceTab === 'record' ? (
                <>
                  <p className="pdo-landing-kicker">What changes</p>
                  <ol className="pdo-landing-log">
                    <li>
                      <b>Setup</b>
                      <small>{setup ? `1 saved · ${setup.harness} · ${setup.model}` : 'No reusable setup'}</small>
                    </li>
                    <li>
                      <b>Identity</b>
                      <small>{agent ? `${agent.name} · agent-01 · revision 01 · ${agent.published ? 'published' : 'draft'}` : 'Created only after review'}</small>
                    </li>
                    <li>
                      <b>Run target</b>
                      <small>{runningCount ? 'Local · this PC' : 'No run requested'}</small>
                    </li>
                    <li>
                      <b>Session</b>
                      <small>{page === 'running' ? phase || 'Binding the exact session…' : runningCount ? 'Local · generation 1' : 'No current binding'}</small>
                    </li>
                    <li>
                      <b>Reply</b>
                      <small>{replyCount ? `${replyCount} in the original thread` : 'Awaiting a turn'}</small>
                    </li>
                  </ol>
                  <div className="pdo-landing-empty">
                    <h3>Project agent</h3>
                    <p>The product owns the agent. The local runner owns the session. The session can change without renaming the agent.</p>
                  </div>
                </>
              ) : (
                <>
                  <p className="pdo-landing-kicker">Cloud storage</p>
                  <p className="pdo-landing-note">{project ? `Project · ${project}` : 'No project yet'}. The setup is reusable. Each agent revision is separate.</p>
                  {setup ? (
                    <pre className="pdo-landing-data">{`orgs/org-01/runtimes/setup-01/setup.json\n${setup.harness} · ${setup.model}`}</pre>
                  ) : (
                    <p className="pdo-landing-note">No setup or agent saved.</p>
                  )}
                  {agent ? (
                    <pre className="pdo-landing-data">{`orgs/org-01/projects/prj-01/agents/agent-01/revisions/rev-01/agent.json\n${agent.name} → setup-01\n${agent.memory}`}</pre>
                  ) : null}
                </>
              )}
              <p className="pdo-landing-tracefoot">Status updates as you create. Simulated data, no credentials.</p>
            </aside>
          </div>
        </section>

        <div className="pdo-landing-close">
          <p>Your project can have agents on its team.</p>
          <Link className="pdo-landing-button" to={APP_ROUTES.signup}>
            Create account
          </Link>
        </div>
      </div>
    </main>
  )
}

function PreviewScreen({
  kicker,
  title,
  body,
  children,
}: {
  kicker: string
  title: string
  body: string
  children: ReactNode
}) {
  return (
    <div className="pdo-landing-screen">
      <p className="pdo-landing-kicker">{kicker}</p>
      <h2>{title}</h2>
      <p>{body}</p>
      {children}
    </div>
  )
}

function SetupFields({
  draft,
  onProvider,
  onChange,
}: {
  draft: Draft
  onProvider: (provider: string) => void
  onChange: (next: Partial<Draft>) => void
}) {
  return (
    <div className="pdo-landing-fields">
      <label className="pdo-landing-field">
        Model provider / profile
        <select value={draft.provider} onChange={(event) => onProvider(event.target.value)}>
          {PROVIDERS.map((provider) => <option key={provider}>{provider}</option>)}
        </select>
      </label>
      <label className="pdo-landing-field">
        Model
        <select value={draft.model} onChange={(event) => onChange({ model: event.target.value })}>
          {MODELS[draft.provider].map((model) => <option key={model}>{model}</option>)}
        </select>
      </label>
      <label className="pdo-landing-field">
        Compatible harness
        <select value={draft.harness} onChange={(event) => onChange({ harness: event.target.value })}>
          {HARNESSES[draft.provider].map((harness) => <option key={harness}>{harness}</option>)}
        </select>
      </label>
      <div className="pdo-landing-field">
        Model location
        <div className="pdo-landing-inset">{draft.provider === 'Approved model profile' ? 'Set by verified profile' : 'Provider service'}</div>
      </div>
    </div>
  )
}

function AgentSummary({ draft }: { draft: Draft }) {
  return (
    <>
      <dl className="pdo-landing-facts">
        <div><dt>Setup</dt><dd>{draft.provider} · {draft.model}</dd></div>
        <div><dt>Harness</dt><dd>{draft.harness} · {draft.account}</dd></div>
        <div><dt>Identity</dt><dd>{draft.name} · {draft.role}</dd></div>
        <div><dt>Resources</dt><dd>{RESOURCES.filter((_, index) => draft.permissions[index]).join(', ') || 'No extra assignments'}</dd></div>
        <div><dt>Continuity</dt><dd>{draft.memory}</dd></div>
      </dl>
      <p className="pdo-landing-inset">{draft.instructions}</p>
    </>
  )
}

export default function LandingPage() {
  const { account, isAuthenticated } = useAuth()

  if (isAuthenticated && account) {
    return <Navigate to={authRedirectDestination(account)} replace />
  }

  return <OpeningLanding />
}
