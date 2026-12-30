import { useEngine } from '../lib/engine'
import { supports } from '../../../shared/engine'
import { ui } from "../lib/i18n"
import { useEffect, useMemo, useState } from 'react'
import { ArrowLeft, Bot, Eye, History, Plus, Shapes, Sparkles, Trash2, Undo2, Zap, X } from 'lucide-react'
import { collieClient, type ActiveAgent, type ArtifactVersion, type CollieSkill, type Subagent, type SubagentStarter } from '../lib/ipc'
import AgentAvatar from '../components/AgentAvatar'
import SubagentRoster from '../components/SubagentRoster'

function summarizeDescription(description: string): string {
  const clean = description.replace(/\s+/g, ' ').trim()
  if (!clean) return 'A specialized Collie helper.'
  const firstSentence = clean.split(/(?<=[.!?])\s/)[0]
  return firstSentence.length > 108
    ? `${firstSentence.slice(0, 105).trimEnd()}…`
    : firstSentence
}

const AGENT_CATEGORIES = ['All', 'Work', 'Life', 'Research', 'Creative', 'General'] as const
type AgentCategory = (typeof AGENT_CATEGORIES)[number]

function agentCategory(agent: Pick<Subagent, 'name' | 'description'> | SubagentStarter): AgentCategory {
  const copy = `${agent.name} ${agent.description}`.toLowerCase()
  if (/(research|web|source|fact|investigat|market|competitor)/.test(copy)) return 'Research'
  if (/(write|creative|design|content|story|brand|image)/.test(copy)) return 'Creative'
  if (/(trip|travel|meal|home|family|health|fitness|shopping|personal)/.test(copy)) return 'Life'
  if (/(work|project|meeting|email|code|analyst|data|report|business|finance)/.test(copy)) return 'Work'
  return 'General'
}

export default function AgentsScreen(): React.JSX.Element {
  const hasSkills = supports(useEngine(), 'skills')
  const [agents, setAgents] = useState<Subagent[]>([])
  const [starters, setStarters] = useState<SubagentStarter[]>([])
  const [selectedId, setSelectedId] = useState<string | null>(null)
  const [loading, setLoading] = useState(true)
  const [busy, setBusy] = useState(false)
  const [creating, setCreating] = useState(false)
  const [name, setName] = useState('')
  const [description, setDescription] = useState('')
  const [prompt, setPrompt] = useState('')
  const [executionPosture, setExecutionPosture] =
    useState<'read_only' | 'inherit'>('read_only')
  const [notice, setNotice] = useState('')
  const [skills, setSkills] = useState<CollieSkill[]>([])
  const [category, setCategory] = useState<AgentCategory>('All')
  const [versions, setVersions] = useState<ArtifactVersion[]>([])
  const [versionRevision, setVersionRevision] = useState(0)
  const [undoingId, setUndoingId] = useState<string | null>(null)
  const [activeAgents, setActiveAgents] = useState<ActiveAgent[]>([])
  const [recentAgents, setRecentAgents] = useState<ActiveAgent[]>([])

  const selected = useMemo(
    () => agents.find((agent) => agent.id === selectedId) ?? null,
    [agents, selectedId]
  )

  const refresh = async (): Promise<void> => {
    if (new URLSearchParams(window.location.search).has('preview')) {
      setLoading(false)
      return
    }
    try {
      const [data, skillData] = await Promise.all([
        collieClient.listSubagents(),
        hasSkills ? collieClient.listSkills().catch(() => ({ skills: [] })) : { skills: [] }
      ])
      setAgents(data.subagents)
      setStarters(data.starters)
      setSkills(skillData.skills)
      setSelectedId((current) =>
        current && data.subagents.some((agent) => agent.id === current) ? current : null
      )
    } catch {
      setNotice('I could not round up your agents just yet.')
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => {
    void refresh()
  }, [])

  // Live roster: serialized 2 s poll of the subagent activity feed while
  // this screen is mounted. Requests never overlap — the next tick is
  // scheduled only after the previous one settles (success or failure) — and
  // a stale response can never overwrite newer state. Three failed polls in a
  // row clear the "working" rows so a stalled core doesn't leave ghosts.
  // Nothing is persisted client-side; polling stops on unmount.
  useEffect(() => {
    if (new URLSearchParams(window.location.search).has('preview')) return
    let cancelled = false
    let inFlight = false
    let generation = 0
    let consecutiveFailures = 0
    let timer: number | undefined
    const poll = async (): Promise<void> => {
      if (inFlight || cancelled) return
      inFlight = true
      const requestGeneration = ++generation
      try {
        const activity = await collieClient.getSubagentActivity()
        if (cancelled || requestGeneration !== generation) return
        consecutiveFailures = 0
        setActiveAgents(activity.active_agents)
        setRecentAgents(activity.recent_agents)
      } catch {
        if (cancelled || requestGeneration !== generation) return
        consecutiveFailures += 1
        if (consecutiveFailures >= 3) {
          // The core has been unreachable for a while: stop showing stale
          // "working" rows. Settled rows are historical facts and may stay.
          setActiveAgents([])
        }
      } finally {
        inFlight = false
        if (!cancelled) timer = window.setTimeout(() => void poll(), 2000)
      }
    }
    void poll()
    return () => {
      cancelled = true
      if (timer !== undefined) window.clearTimeout(timer)
    }
  }, [])

  useEffect(() => {
    setPrompt(selected?.system_prompt ?? '')
    setExecutionPosture(selected?.execution_posture ?? 'read_only')
  }, [selected])

  useEffect(() => {
    let cancelled = false
    if (!selected?.filename || new URLSearchParams(window.location.search).has('preview')) {
      setVersions([])
      return
    }
    collieClient
      .listVersions({ artifact_type: 'subagent', artifact_key: selected.filename })
      .then(({ versions }) => {
        if (!cancelled) setVersions(versions)
      })
      .catch(() => {
        if (!cancelled) setVersions([])
      })
    return () => { cancelled = true }
  }, [selected?.filename, versionRevision])

  const undoVersion = async (versionId: string): Promise<void> => {
    setUndoingId(versionId)
    try {
      await collieClient.rollbackArtifact(versionId)
      await refresh()
      const { versions: fresh } = await collieClient.listVersions({
        artifact_type: 'subagent',
        artifact_key: selected?.filename
      })
      setVersions(fresh)
      setNotice('Undone — the earlier version is back.')
    } catch (error) {
      setNotice(error instanceof Error ? error.message : 'I could not undo that change.')
    } finally {
      setUndoingId(null)
    }
  }

  const createAgent = async (
    nextName = name.trim(),
    nextDescription = description.trim(),
    systemPrompt?: string,
    executionPosture: 'read_only' | 'inherit' = 'read_only'
  ): Promise<void> => {
    if (!nextName) return
    setBusy(true)
    setNotice('')
    try {
      const result = await collieClient.createSubagent(
        nextName,
        nextDescription,
        systemPrompt,
        executionPosture
      )
      await refresh()
      setSelectedId(result.subagent.id)
      setCreating(false)
      setName('')
      setDescription('')
      setNotice(`${nextName} joined the team.`)
    } catch (error) {
      setNotice(error instanceof Error ? error.message : 'I could not create that agent.')
    } finally {
      setBusy(false)
    }
  }

  const saveAgent = async (): Promise<void> => {
    if (!selected || !prompt.trim()) return
    setBusy(true)
    try {
      await collieClient.updateSubagent(selected.id, {
        system_prompt: prompt.trim(),
        execution_posture: executionPosture
      })
      await refresh()
      setVersionRevision((current) => current + 1)
      setNotice(`${selected.name} is up to date.`)
    } catch (error) {
      setNotice(error instanceof Error ? error.message : 'I could not save those changes.')
    } finally {
      setBusy(false)
    }
  }

  const deleteAgent = async (): Promise<void> => {
    if (!selected || !window.confirm(`Remove ${selected.name} from your team?`)) return
    setBusy(true)
    try {
      await collieClient.deleteSubagent(selected.id)
      setSelectedId(null)
      await refresh()
      setNotice(`${selected.name} is off the team.`)
    } catch (error) {
      setNotice(error instanceof Error ? error.message : 'I could not remove that agent.')
    } finally {
      setBusy(false)
    }
  }

  if (selected) {
    return (
      <main className="section-workspace flex min-w-0 flex-1 flex-col overflow-hidden">
        <header className="section-header section-header--detail">
          <div>
            <button className="section-back" type="button" onClick={() => setSelectedId(null)}>
              <ArrowLeft size={15} /> {ui("All agents")}
            </button>
            <div className="agent-profile-title">
              <AgentAvatar name={selected.name} size={64} />
              <div>
                <div className="workspace-eyebrow">AGENT PROFILE</div>
                <h1>{selected.name}</h1>
              </div>
            </div>
            <p>{selected.description || 'A focused helper on your Collie team.'}</p>
          </div>
          <button
            type="button"
            className="danger-button"
            onClick={() => void deleteAgent()}
            disabled={busy}
          >
            <Trash2 size={15} /> Remove agent
          </button>
        </header>
        <div className="detail-scroll">
          <div className="detail-grid">
            {hasSkills && <section className="detail-card">
              <div className="detail-card-heading">
                <div>
                  <span className="detail-label">Capabilities</span>
                  <h2>Skills this agent can use</h2>
                </div>
                <Shapes size={18} />
              </div>
              <div className="skill-inheritance">
                <b>{skills.filter((skill) => skill.available).length} available skills</b>
                <span>This agent inherits Collie's shared skill set.</span>
              </div>
              <div className="agent-skill-list" aria-label={`Skills available to ${selected.name}`}>
                {skills.map((skill) => (
                  <span key={skill.name} className={skill.available ? '' : 'is-unavailable'}>
                    {skill.name.replace(/-/g, ' ')}
                  </span>
                ))}
              </div>
            </section>}
            <section className="detail-card detail-card--wide">
              <div className="detail-card-heading">
                <div>
                  <span className="detail-label">Advanced</span>
                  <h2>Agent instructions</h2>
                </div>
              </div>
              <p className="detail-help">
                These instructions shape how {selected.name} approaches work and communicates.
              </p>
              <fieldset className="agent-access-control">
                <legend>Action access</legend>
                <p>
                  Choose whether this agent only researches and advises, or can use Collie's
                  approved action tools.
                </p>
                <div>
                  <label className={executionPosture === 'read_only' ? 'is-selected' : ''}>
                    <input
                      type="radio"
                      name="agent-access"
                      value="read_only"
                      checked={executionPosture === 'read_only'}
                      onChange={() => setExecutionPosture('read_only')}
                    />
                    <Eye size={14} />
                    <span><b>Read-only</b><small>Research and recommendations</small></span>
                  </label>
                  <label className={executionPosture === 'inherit' ? 'is-selected' : ''}>
                    <input
                      type="radio"
                      name="agent-access"
                      value="inherit"
                      checked={executionPosture === 'inherit'}
                      onChange={() => setExecutionPosture('inherit')}
                    />
                    <Zap size={14} />
                    <span><b>Can take action</b><small>Uses the chat's approvals and access</small></span>
                  </label>
                </div>
              </fieldset>
              <textarea
                value={prompt}
                onChange={(event) => setPrompt(event.target.value)}
                rows={14}
                className="agent-prompt"
                aria-label={`Instructions for ${selected.name}`}
              />
              <div className="detail-actions">
                <button
                  type="button"
                  className="primary-button"
                  onClick={() => void saveAgent()}
                  disabled={
                    busy ||
                    !prompt.trim() ||
                    (prompt === selected.system_prompt &&
                      executionPosture === selected.execution_posture)
                  }
                >
                  {ui("Save changes")}
                </button>
              </div>
            </section>
            <section className="detail-card detail-card--wide">
              <div className="detail-card-heading">
                <div>
                  <span className="detail-label">{ui("History")}</span>
                  <h2>{ui("Past versions")}</h2>
                </div>
                <History size={18} />
              </div>
              <p className="detail-help">
                Every edit to {selected.name}'s instructions is kept here, so a change
                can always be undone.
              </p>
              {versions.length === 0 ? (
                <p className="detail-help">No recorded changes yet.</p>
              ) : (
                <div className="version-list">
                  {versions.map((version) => (
                    <div className="version-row" key={version.id}>
                      <div className="version-row-main">
                        <b>Version {version.version}</b>
                        <span>
                          {version.status === 'rolled_back' ? 'Already undone · ' : ''}
                          {new Date(version.created_at).toLocaleString()}
                          {version.source === 'collie' || version.source === 'gardener'
                            ? ` · by ${version.source === 'gardener' ? "Collie's gardener" : 'Collie'}`
                            : ''}
                        </span>
                      </div>
                      {version.status === 'applied' && (
                        <button
                          type="button"
                          className="settings-button"
                          disabled={undoingId === version.id}
                          onClick={() => void undoVersion(version.id)}
                        >
                          <Undo2 size={13} /> {undoingId === version.id ? 'Undoing…' : 'Undo'}
                        </button>
                      )}
                    </div>
                  ))}
                </div>
              )}
            </section>
          </div>
          {notice && <p className="inline-notice" role="status">{notice}</p>}
        </div>
      </main>
    )
  }

  const existing = new Set(agents.map((agent) => agent.name.toLowerCase()))
  const availableStarters = starters.filter((starter) => !existing.has(starter.name.toLowerCase()))
  const visibleAgents = category === 'All'
    ? agents
    : agents.filter((agent) => agentCategory(agent) === category)

  return (
    <main className="section-workspace flex min-w-0 flex-1 flex-col overflow-hidden">
      <header className="section-header">
        <div>
          <h1>{ui("Agents")}</h1>
          <p>{ui("Focused helpers with their own instructions and access to Collie's skills.")}</p>
        </div>
        <button
          type="button"
          className="primary-button"
          onClick={() => {
            setExecutionPosture('read_only')
            setCreating(true)
          }}
        >
          <Plus size={16} /> {ui("New agent")}
        </button>
      </header>

      <div className="section-scroll">
        {notice && <p className="inline-notice" role="status">{notice}</p>}
        <SubagentRoster active={activeAgents} recent={recentAgents} />
        <div className="catalog-filters" aria-label="Filter agents by category">
          {AGENT_CATEGORIES.map((item) => (
            <button
              key={item}
              type="button"
              className={category === item ? 'is-active' : ''}
              aria-pressed={category === item}
              onClick={() => setCategory(item)}
            >
              {item}
            </button>
          ))}
        </div>
        {loading ? (
          <div className="section-loading">Rounding up your team...</div>
        ) : visibleAgents.length > 0 ? (
          <div className="agent-grid">
            {visibleAgents.map((agent) => (
              <button
                key={agent.id}
                type="button"
                className="agent-card"
                onClick={() => setSelectedId(agent.id)}
              >
                <AgentAvatar name={agent.name} size={54} />
                <span className="agent-card-copy" title={agent.description || undefined}>
                  <b>{agent.name}</b>
                  <span>{summarizeDescription(agent.description)}</span>
                </span>
                <span className="agent-card-meta">
                  <span><Shapes size={12} /> {agentCategory(agent)}</span>
                  <span>
                    {agent.execution_posture === 'read_only'
                      ? <><Eye size={12} /> Read-only</>
                      : <><Zap size={12} /> Can take action</>}
                  </span>
                </span>
              </button>
            ))}
          </div>
        ) : (
          <div className="section-empty">
            <span className="section-placeholder-icon"><Bot size={24} /></span>
            <h2>Build your first specialist</h2>
            <p>Create an agent for work you do often, or start with one of Collie's favorites.</p>
          </div>
        )}

        {availableStarters.length > 0 && (
          <section className="starter-section">
            <div className="starter-heading">
              <div>
                <span className="detail-label">QUICK START</span>
                <h2>{ui("Ready-made teammates")}</h2>
              </div>
              <Sparkles size={18} />
            </div>
            <div className="starter-grid">
              {availableStarters.map((starter) => (
                <button
                  key={starter.name}
                  type="button"
                  className="starter-card"
                  disabled={busy}
                  onClick={() =>
                    void createAgent(
                      starter.name,
                      starter.description,
                      starter.system_prompt,
                      starter.execution_posture || 'read_only'
                    )
                  }
                >
                  <AgentAvatar name={starter.name} size={42} />
                  <b>{starter.name}</b>
                  <span>{starter.description}</span>
                  <small><Plus size={12} /> Add to team</small>
                </button>
              ))}
            </div>
          </section>
        )}
      </div>

      {creating && (
        <div className="dialog-backdrop" role="presentation">
          <section
            className="dialog-card"
            role="dialog"
            aria-modal="true"
            aria-labelledby="new-agent-title"
          >
            <div className="dialog-heading">
              <div>
                <span className="detail-label">NEW TEAMMATE</span>
                <h2 id="new-agent-title">Create an agent</h2>
              </div>
              <button type="button" className="icon-button" onClick={() => setCreating(false)} aria-label="Close">
                <X size={17} />
              </button>
            </div>
            <label className="form-field">
              <span>Name</span>
              <input value={name} onChange={(event) => setName(event.target.value)} placeholder="Trip Planner" autoFocus />
            </label>
            <label className="form-field">
              <span>What should this agent be good at?</span>
              <textarea
                value={description}
                onChange={(event) => setDescription(event.target.value)}
                rows={4}
                placeholder="Plans trips, compares options, and builds practical itineraries."
              />
            </label>
            <fieldset className="agent-access-control agent-access-control--dialog">
              <legend>Action access</legend>
              <p>You can change this later from the agent profile.</p>
              <div>
                <label className={executionPosture === 'read_only' ? 'is-selected' : ''}>
                  <input
                    type="radio"
                    name="new-agent-access"
                    value="read_only"
                    checked={executionPosture === 'read_only'}
                    onChange={() => setExecutionPosture('read_only')}
                  />
                  <Eye size={14} />
                  <span><b>Read-only</b><small>Research and advise</small></span>
                </label>
                <label className={executionPosture === 'inherit' ? 'is-selected' : ''}>
                  <input
                    type="radio"
                    name="new-agent-access"
                    value="inherit"
                    checked={executionPosture === 'inherit'}
                    onChange={() => setExecutionPosture('inherit')}
                  />
                  <Zap size={14} />
                  <span><b>Can take action</b><small>Subject to approvals</small></span>
                </label>
              </div>
            </fieldset>
            <p className="dialog-hint">Collie will write the detailed instructions. You can refine them afterward.</p>
            <div className="dialog-actions">
              <button type="button" className="secondary-button" onClick={() => setCreating(false)}>{ui("Cancel")}</button>
              <button
                type="button"
                className="primary-button"
                disabled={busy || !name.trim()}
                onClick={() =>
                  void createAgent(name.trim(), description.trim(), undefined, executionPosture)
                }
              >
                {busy ? 'Writing instructions...' : 'Create agent'}
              </button>
            </div>
          </section>
        </div>
      )}
    </main>
  )
}
