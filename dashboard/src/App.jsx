import { useState, useEffect, useRef, useCallback, useReducer } from "react"

// ── Constants ────────────────────────────────────────────────────────────────

const API = import.meta.env.VITE_API_URL || window.location.origin
const WS_BASE = API.replace(/^http/, "ws")

const STATUS_COLOR = {
  running:    "text-blue-400",
  done:       "text-emerald-400",
  error:      "text-red-400",
  escalation: "text-amber-400",
  recovery:   "text-purple-400",
  complete:   "text-emerald-400",
  pending:    "text-zinc-500",
}

const STATUS_BG = {
  running:    "border-l-blue-500",
  done:       "border-l-emerald-500",
  error:      "border-l-red-500",
  escalation: "border-l-amber-500",
  recovery:   "border-l-purple-500",
  complete:   "border-l-emerald-500",
  pending:    "border-l-zinc-700",
}

const AGENT_COLOR = {
  conductor:         "bg-purple-500/10 text-purple-300",
  process_scout:     "bg-blue-500/10 text-blue-300",
  action_executor:   "bg-emerald-500/10 text-emerald-300",
  verifier_agent:    "bg-teal-500/10 text-teal-300",
  escalation_manager:"bg-amber-500/10 text-amber-300",
  system:            "bg-zinc-500/10 text-zinc-400",
}

// ── State reducer ─────────────────────────────────────────────────────────────

const initialState = {
  workflows: {},       // id → workflow state
  activeId: null,
  events: [],          // live event feed for active workflow
  metrics: null,
  wsStatus: "disconnected",
  auditEntries: [],
  auditVerified: null,
}

function reducer(state, action) {
  switch (action.type) {
    case "SET_METRICS":
      return { ...state, metrics: action.payload }

    case "WS_STATUS":
      return { ...state, wsStatus: action.payload }

    case "WORKFLOW_STARTED":
      return {
        ...state,
        activeId: action.payload.id,
        events: [],
        auditEntries: [],
        auditVerified: null,
        workflows: {
          ...state.workflows,
          [action.payload.id]: { id: action.payload.id, type: action.payload.workflowType, status: "running", events: [] },
        },
      }

    case "STEP_UPDATE": {
      const ev = action.payload
      const newEvent = {
        id: Date.now() + Math.random(),
        timestamp: ev.timestamp || Date.now() / 1000,
        agent: ev.agent,
        message: ev.message,
        status: ev.status,
        progress: ev.progress_pct,
        stepsDone: ev.steps_done,
        totalSteps: ev.total_steps,
        errorsFixed: ev.errors_fixed,
        humanTouches: ev.human_touches,
        isComplete: ev.is_complete,
      }
      const updatedWf = {
        ...state.workflows[ev.workflow_id],
        progress: ev.progress_pct,
        stepsDone: ev.steps_done,
        totalSteps: ev.total_steps,
        errorsFixed: ev.errors_fixed,
        humanTouches: ev.human_touches,
        status: ev.is_complete ? "complete" : "running",
      }
      return {
        ...state,
        events: state.activeId === ev.workflow_id ? [...state.events, newEvent] : state.events,
        workflows: { ...state.workflows, [ev.workflow_id]: updatedWf },
      }
    }

    case "WORKFLOW_COMPLETE": {
      const ev = action.payload
      const completedWf = {
        ...state.workflows[ev.workflow_id],
        status: "complete",
        summary: ev.summary,
        duration: ev.duration_s,
        metrics: ev.metrics,
      }
      return {
        ...state,
        workflows: { ...state.workflows, [ev.workflow_id]: completedWf },
      }
    }

    case "WORKFLOW_ERROR": {
      const updatedWf = { ...state.workflows[action.payload.id], status: "error", error: action.payload.error }
      return {
        ...state,
        workflows: { ...state.workflows, [action.payload.id]: updatedWf },
        events: [
          ...state.events,
          { id: Date.now(), agent: "system", message: `✗ ${action.payload.error}`, status: "error", timestamp: Date.now() / 1000 },
        ],
      }
    }

    case "SELECT_WORKFLOW":
      return { ...state, activeId: action.payload, events: [], auditEntries: [], auditVerified: null }

    case "SET_AUDIT":
      return { ...state, auditEntries: action.payload.entries, auditVerified: action.payload.valid }

    default:
      return state
  }
}

// ── API helpers ───────────────────────────────────────────────────────────────

const api = {
  post: (path, body) =>
    fetch(`${API}${path}`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }).then(r => r.json()),
  get: (path) => fetch(`${API}${path}`).then(r => r.json()),
}

// ── Root App ──────────────────────────────────────────────────────────────────

export default function App() {
  const [state, dispatch] = useReducer(reducer, initialState)
  const wsRef = useRef(null)
  const auditPollRef = useRef(null)

  // ── Metrics polling ─────────────────────────────────────────────────────────
  useEffect(() => {
    const poll = async () => {
      try {
        const data = await api.get("/metrics")
        dispatch({ type: "SET_METRICS", payload: data })
        // Sync completed workflows
        Object.entries(data.workflows || {}).forEach(([id, wf]) => {
          dispatch({ type: "STEP_UPDATE", payload: { workflow_id: id, ...wf, progress_pct: wf.status === "complete" ? 100 : 0 } })
        })
      } catch {}
    }
    poll()
    const id = setInterval(poll, 3000)
    return () => clearInterval(id)
  }, [])

  // ── WebSocket management ────────────────────────────────────────────────────
  const connectWS = useCallback((workflowId) => {
    if (wsRef.current) wsRef.current.close()
    if (auditPollRef.current) clearInterval(auditPollRef.current)

    dispatch({ type: "WS_STATUS", payload: "connecting" })
    const ws = new WebSocket(`${WS_BASE}/ws/${workflowId}`)
    wsRef.current = ws

    ws.onopen = () => dispatch({ type: "WS_STATUS", payload: "connected" })
    ws.onclose = () => dispatch({ type: "WS_STATUS", payload: "disconnected" })

    ws.onmessage = (e) => {
      const ev = JSON.parse(e.data)
      if (ev.type === "step_update") dispatch({ type: "STEP_UPDATE", payload: ev })
      if (ev.type === "workflow_complete") dispatch({ type: "WORKFLOW_COMPLETE", payload: ev })
      if (ev.type === "error") dispatch({ type: "WORKFLOW_ERROR", payload: { id: workflowId, error: ev.error } })
    }

    // Poll audit trail
    const pollAudit = async () => {
      try {
        const [auditData, verifyData] = await Promise.all([
          api.get(`/workflows/${workflowId}/audit`),
          api.get(`/audit/verify/${workflowId}`),
        ])
        dispatch({ type: "SET_AUDIT", payload: { entries: auditData.entries || [], valid: verifyData.valid } })
      } catch {}
    }
    pollAudit()
    auditPollRef.current = setInterval(pollAudit, 2500)
  }, [])

  // ── Trigger workflow ────────────────────────────────────────────────────────
  const triggerWorkflow = useCallback(async (type, payload = {}) => {
    const endpoints = {
      onboarding: ["/workflows/onboarding", payload],
      meeting: ["/workflows/meeting", {}],
      sla: ["/workflows/sla", { request_id: "REQ-2291" }],
    }
    const [path, body] = endpoints[type] || [null, null]
    if (!path) return

    const data = await api.post(path, body)
    const workflowId = data.workflow_id || data.batch_id
    dispatch({ type: "WORKFLOW_STARTED", payload: { id: workflowId, workflowType: type } })
    connectWS(workflowId)
    return workflowId
  }, [connectWS])

  const selectWorkflow = useCallback((id) => {
    dispatch({ type: "SELECT_WORKFLOW", payload: id })
    connectWS(id)
  }, [connectWS])

  const activeWf = state.workflows[state.activeId]

  return (
    <div className="min-h-screen bg-[#0a0a0d] text-zinc-200 font-mono text-sm flex flex-col">
      <Header wsStatus={state.wsStatus} metrics={state.metrics} />
      <div className="flex flex-1 overflow-hidden">
        <LeftPanel
          workflows={state.workflows}
          activeId={state.activeId}
          onSelect={selectWorkflow}
          onTrigger={triggerWorkflow}
          integrations={state.metrics?.integrations}
        />
        <CenterPanel
          events={state.events}
          activeWorkflow={activeWf}
        />
        <RightPanel
          metrics={state.metrics}
          auditEntries={state.auditEntries}
          auditVerified={state.auditVerified}
          activeWorkflow={activeWf}
        />
      </div>
    </div>
  )
}

// ── Header ────────────────────────────────────────────────────────────────────

function Header({ wsStatus, metrics }) {
  const cost = metrics?.model_usage?.total_cost_usd || 0
  return (
    <header className="flex items-center justify-between px-5 py-3 border-b border-white/[0.07] bg-[#111115] sticky top-0 z-50">
      <div>
        <div className="text-base font-bold tracking-tight">
          Orchestr<span className="text-purple-400">IX</span>
        </div>
        <div className="text-[10px] text-zinc-500 mt-0.5">Autonomous Enterprise Workflow Agent · ET AI Hackathon 2026</div>
      </div>
      <div className="flex items-center gap-4">
        <span className="text-[10px] text-teal-400 bg-teal-400/10 border border-teal-400/20 rounded-full px-3 py-1">
          ${cost.toFixed(6)} spent
        </span>
        <div className="flex items-center gap-2 text-[10px]">
          <span className={`w-2 h-2 rounded-full ${wsStatus === "connected" ? "bg-emerald-400 shadow-[0_0_6px_rgba(52,211,153,0.8)]" : wsStatus === "connecting" ? "bg-amber-400 animate-pulse" : "bg-zinc-600"}`} />
          <span className="text-zinc-400">{wsStatus}</span>
        </div>
      </div>
    </header>
  )
}

// ── Left Panel: Workflow List + Trigger Controls ───────────────────────────────

function LeftPanel({ workflows, activeId, onSelect, onTrigger, integrations }) {
  const [triggering, setTriggering] = useState(null)
  const [showOnboardForm, setShowOnboardForm] = useState(false)
  const [onboardPayload, setOnboardPayload] = useState({
    full_name: "Priya Mehta", department: "Engineering",
    level: "L4", start_date: "2026-03-31",
    manager_name: "Arjun Kumar", buddy_name: "Pradeep Nair",
  })

  const trigger = async (type, payload) => {
    setTriggering(type)
    try {
      await onTrigger(type, payload)
    } finally {
      setTriggering(null)
      setShowOnboardForm(false)
    }
  }

  const wfList = Object.entries(workflows).sort((a, b) => (b[1].started_at || 0) - (a[1].started_at || 0))

  return (
    <div className="w-56 flex flex-col border-r border-white/[0.07] bg-[#111115] overflow-y-auto">
      <div className="p-3 border-b border-white/[0.07]">
        <div className="text-[9px] text-zinc-500 uppercase tracking-widest mb-2">Trigger Workflow</div>
        <button
          onClick={() => setShowOnboardForm(v => !v)}
          className="w-full text-left text-[11px] px-2 py-1.5 rounded bg-purple-500/10 text-purple-300 border border-purple-500/20 hover:bg-purple-500/20 transition mb-1"
        >
          👤 Employee Onboarding
        </button>

        {showOnboardForm && (
          <div className="mt-2 space-y-1.5 bg-white/[0.03] rounded p-2 border border-white/[0.05]">
            {Object.entries(onboardPayload).map(([key, val]) => (
              <div key={key}>
                <div className="text-[9px] text-zinc-500 mb-0.5">{key.replace(/_/g, " ")}</div>
                <input
                  className="w-full text-[10px] bg-white/[0.05] border border-white/[0.08] rounded px-1.5 py-1 text-zinc-200 focus:outline-none focus:border-purple-500/50"
                  value={val}
                  onChange={e => setOnboardPayload(p => ({ ...p, [key]: e.target.value }))}
                />
              </div>
            ))}
            <button
              disabled={!!triggering}
              onClick={() => trigger("onboarding", onboardPayload)}
              className="w-full text-[10px] py-1 rounded bg-purple-500 text-white hover:bg-purple-600 disabled:opacity-40 transition mt-1"
            >
              {triggering === "onboarding" ? "Starting…" : "▶ Run"}
            </button>
          </div>
        )}

        <button
          disabled={!!triggering}
          onClick={() => trigger("meeting")}
          className="w-full text-left text-[11px] px-2 py-1.5 rounded bg-blue-500/10 text-blue-300 border border-blue-500/20 hover:bg-blue-500/20 transition mb-1 disabled:opacity-40"
        >
          📋 Meeting → Actions
        </button>
        <button
          disabled={!!triggering}
          onClick={() => trigger("sla")}
          className="w-full text-left text-[11px] px-2 py-1.5 rounded bg-amber-500/10 text-amber-300 border border-amber-500/20 hover:bg-amber-500/20 transition disabled:opacity-40"
        >
          ⏱ SLA Breach Prevention
        </button>
      </div>

      <div className="flex-1 overflow-y-auto">
        <div className="text-[9px] text-zinc-500 uppercase tracking-widest px-3 pt-3 pb-1">Workflows</div>
        {wfList.length === 0 && (
          <div className="px-3 text-[10px] text-zinc-600">No workflows yet</div>
        )}
        {wfList.map(([id, wf]) => (
          <button
            key={id}
            onClick={() => onSelect(id)}
            className={`w-full text-left px-3 py-2 text-[10px] border-l-2 transition hover:bg-white/[0.03] ${
              id === activeId ? "border-l-purple-500 bg-purple-500/5" : "border-l-transparent"
            }`}
          >
            <div className="flex items-center justify-between">
              <span className={`font-medium ${id === activeId ? "text-zinc-200" : "text-zinc-400"}`}>
                {wf.type || "workflow"}
              </span>
              <StatusDot status={wf.status} />
            </div>
            <div className="text-zinc-600 text-[9px] mt-0.5">{id.slice(-8)}</div>
            {wf.status === "running" && wf.progress != null && (
              <div className="mt-1 h-0.5 bg-zinc-800 rounded">
                <div className="h-0.5 bg-purple-500 rounded transition-all duration-500" style={{ width: `${wf.progress}%` }} />
              </div>
            )}
          </button>
        ))}
      </div>

      {/* Integration health */}
      <div className="p-3 border-t border-white/[0.07]">
        <div className="text-[9px] text-zinc-500 uppercase tracking-widest mb-2">Integrations</div>
        {Object.entries(integrations || {}).map(([name, info]) => (
          <div key={name} className="flex items-center justify-between mb-1">
            <span className="text-[10px] text-zinc-400 capitalize">{name}</span>
            <span className={`text-[9px] ${info.mode === "real" ? "text-emerald-400" : "text-zinc-600"}`}>
              {info.mode}
            </span>
          </div>
        ))}
      </div>
    </div>
  )
}

// ── Center Panel: Live Agent Event Feed ───────────────────────────────────────

function CenterPanel({ events, activeWorkflow }) {
  const feedRef = useRef(null)

  useEffect(() => {
    if (feedRef.current) {
      feedRef.current.scrollTop = feedRef.current.scrollHeight
    }
  }, [events])

  return (
    <div className="flex-1 flex flex-col overflow-hidden">
      {/* Workflow header */}
      {activeWorkflow && (
        <div className="px-4 py-2 border-b border-white/[0.07] bg-[#111115] flex items-center justify-between">
          <div className="flex items-center gap-3">
            <StatusDot status={activeWorkflow.status} />
            <span className="text-zinc-300 text-[11px] font-medium capitalize">{activeWorkflow.type} workflow</span>
            <span className="text-zinc-600 text-[10px]">{activeWorkflow.id?.slice(-8)}</span>
          </div>
          <div className="flex items-center gap-4 text-[10px] text-zinc-500">
            {activeWorkflow.stepsDone != null && (
              <span>{activeWorkflow.stepsDone}/{activeWorkflow.totalSteps} steps</span>
            )}
            {activeWorkflow.errorsFixed > 0 && (
              <span className="text-purple-400">{activeWorkflow.errorsFixed} recovered</span>
            )}
            {activeWorkflow.humanTouches > 0 && (
              <span className="text-amber-400">{activeWorkflow.humanTouches} escalated</span>
            )}
          </div>
        </div>
      )}

      {/* Progress bar */}
      {activeWorkflow?.status === "running" && (
        <div className="h-0.5 bg-zinc-900">
          <div
            className="h-0.5 bg-gradient-to-r from-purple-500 to-teal-500 transition-all duration-700"
            style={{ width: `${activeWorkflow.progress || 0}%` }}
          />
        </div>
      )}

      {/* Event feed */}
      <div ref={feedRef} className="flex-1 overflow-y-auto p-4 space-y-2">
        {!activeWorkflow && (
          <div className="text-center text-zinc-600 mt-20 text-[12px] leading-loose">
            ← Select a workflow or trigger a new one<br />
            <span className="text-[10px]">Live agent actions stream here via WebSocket</span>
          </div>
        )}

        {activeWorkflow?.summary && activeWorkflow.status === "complete" && (
          <div className="rounded-lg border border-emerald-500/20 bg-emerald-500/5 p-3 mb-3">
            <div className="text-emerald-400 text-[11px] font-medium mb-1">✅ Workflow Complete</div>
            <div className="text-zinc-300 text-[11px]">{activeWorkflow.summary}</div>
            {activeWorkflow.metrics && (
              <div className="flex gap-4 mt-2 text-[10px] text-zinc-500">
                <span>{activeWorkflow.metrics.auto_steps} automated</span>
                <span>{activeWorkflow.metrics.errors_fixed} recovered</span>
                <span>{activeWorkflow.metrics.human_touches} escalated</span>
                <span>${activeWorkflow.metrics.cost_usd?.toFixed(6)} cost</span>
              </div>
            )}
          </div>
        )}

        {events.map(ev => (
          <EventCard key={ev.id} event={ev} />
        ))}

        {activeWorkflow?.status === "running" && (
          <div className="flex items-center gap-2 text-[10px] text-blue-400 py-1">
            <span className="animate-pulse">●</span>
            <span>Agent running…</span>
          </div>
        )}
      </div>
    </div>
  )
}

function EventCard({ event }) {
  const agentClass = AGENT_COLOR[event.agent] || "bg-zinc-500/10 text-zinc-400"
  const borderClass = STATUS_BG[event.status] || "border-l-zinc-700"
  const ts = new Date(event.timestamp * 1000).toTimeString().slice(0, 8)

  return (
    <div className={`rounded border border-white/[0.06] bg-[#111115] p-2.5 border-l-2 ${borderClass}`}>
      <div className="flex items-start gap-2">
        <span className={`text-[9px] px-1.5 py-0.5 rounded-full flex-shrink-0 mt-0.5 ${agentClass}`}>
          {event.agent?.replace(/_/g, " ")}
        </span>
        <div className="flex-1 min-w-0">
          <div className={`text-[11px] leading-relaxed ${STATUS_COLOR[event.status] || "text-zinc-300"}`}>
            {event.message}
          </div>
        </div>
        <span className="text-[9px] text-zinc-600 flex-shrink-0">{ts}</span>
      </div>
    </div>
  )
}

// ── Right Panel: Metrics + Audit Trail ───────────────────────────────────────

function RightPanel({ metrics, auditEntries, auditVerified, activeWorkflow }) {
  const usage = metrics?.model_usage || {}
  const byModel = usage.by_model || {}

  const modelColors = {
    "llama-3.3-70b-versatile": "bg-purple-500",
    "llama-3.1-8b-instant": "bg-blue-500",
    "gemma2-9b-it": "bg-teal-500",
  }

  const maxCost = Math.max(...Object.values(byModel).map(m => m.cost_usd || 0), 0.001)

  return (
    <div className="w-72 flex flex-col border-l border-white/[0.07] bg-[#111115] overflow-y-auto">
      {/* Metrics grid */}
      <div className="grid grid-cols-2 border-b border-white/[0.07]">
        {[
          { label: "Auto Steps", value: activeWorkflow?.stepsDone ?? "—", sub: "no human needed" },
          { label: "Errors Fixed", value: activeWorkflow?.errorsFixed ?? "—", sub: "self-recovered" },
          { label: "Escalations", value: activeWorkflow?.humanTouches ?? "—", sub: "human touches" },
          { label: "Duration", value: activeWorkflow?.duration ? `${activeWorkflow.duration}s` : "—", sub: "elapsed" },
        ].map(({ label, value, sub }) => (
          <div key={label} className="p-3 border-r border-b border-white/[0.07] last:border-r-0">
            <div className="text-2xl font-bold text-zinc-100 leading-tight">{value}</div>
            <div className="text-[9px] text-zinc-500 uppercase tracking-widest mt-0.5">{label}</div>
            <div className="text-[9px] text-zinc-600">{sub}</div>
          </div>
        ))}
      </div>

      {/* LLM usage */}
      <div className="p-3 border-b border-white/[0.07]">
        <div className="text-[9px] text-zinc-500 uppercase tracking-widest mb-2">
          LLM Usage — Groq (free tier)
        </div>
        {Object.entries(byModel).length === 0 && (
          <div className="text-[10px] text-zinc-600">No LLM calls yet</div>
        )}
        {Object.entries(byModel).map(([model, data]) => {
          const shortName = model.split("-").slice(0, 2).join("-")
          const pct = Math.min(100, (data.cost_usd / maxCost) * 100)
          const colorClass = modelColors[model] || "bg-zinc-500"
          return (
            <div key={model} className="mb-2">
              <div className="flex justify-between text-[10px] mb-0.5">
                <span className="text-zinc-400">{shortName}</span>
                <span className="text-zinc-500">${data.cost_usd?.toFixed(6)}</span>
              </div>
              <div className="h-1 bg-zinc-800 rounded">
                <div className={`h-1 rounded transition-all duration-500 ${colorClass}`} style={{ width: `${pct}%` }} />
              </div>
              <div className="text-[9px] text-zinc-600">{data.calls} calls · {data.input_tokens + data.output_tokens} tokens</div>
            </div>
          )
        })}
      </div>

      {/* Audit trail */}
      <div className="flex-1 overflow-y-auto p-3">
        <div className="flex items-center justify-between mb-2">
          <div className="text-[9px] text-zinc-500 uppercase tracking-widest">Immutable Audit Ledger</div>
          {auditVerified != null && (
            <span className={`text-[9px] px-1.5 py-0.5 rounded ${auditVerified ? "text-emerald-400 bg-emerald-400/10" : "text-red-400 bg-red-400/10"}`}>
              {auditVerified ? "✓ intact" : "✗ TAMPERED"}
            </span>
          )}
        </div>

        {auditEntries.length === 0 && (
          <div className="text-[10px] text-zinc-600">No audit entries yet</div>
        )}

        {[...auditEntries].reverse().slice(0, 20).map((entry, i) => {
          const ts = new Date(entry.timestamp * 1000).toTimeString().slice(0, 8)
          const statusColor = {
            done: "text-emerald-400", failed: "text-red-400",
            escalating: "text-amber-400", escalated: "text-amber-400",
            retrying: "text-purple-400", running: "text-blue-400",
          }[entry.status] || "text-zinc-500"
          return (
            <div key={i} className="py-2 border-b border-white/[0.05] last:border-0">
              <div className="flex justify-between text-[9px] text-zinc-600 mb-0.5">
                <span>{ts}</span>
                <span className="capitalize">{entry.agent?.replace(/_/g, " ")}</span>
              </div>
              <div className={`text-[10px] ${statusColor}`}>
                {entry.action} <span className="text-zinc-600">→</span> {entry.status}
              </div>
              {entry.reasoning && (
                <div className="text-[9px] text-zinc-600 mt-0.5 truncate">{entry.reasoning}</div>
              )}
              <div className="text-[8px] text-zinc-700 font-mono mt-0.5">
                in:{entry.input_hash?.slice(0, 8)} out:{entry.output_hash?.slice(0, 8)}
              </div>
            </div>
          )
        })}
      </div>
    </div>
  )
}

// ── StatusDot ─────────────────────────────────────────────────────────────────

function StatusDot({ status }) {
  const colors = {
    running: "bg-blue-400 animate-pulse",
    complete: "bg-emerald-400",
    error: "bg-red-400",
    pending: "bg-zinc-600",
  }
  return <span className={`inline-block w-2 h-2 rounded-full ${colors[status] || "bg-zinc-600"}`} />
}