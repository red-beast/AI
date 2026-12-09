import { useEffect, useState } from 'react'
import './App.css'

type Flow = {
  id: string
  name: string
  runs: number
  success: number
  tone: string
  model?: string
  steps: FlowStep[]
}

type FlowStep = {
  id: string
  type: string
  title: string
  prompt?: string
  code?: string
  functionName?: string
  language?: string
  description?: string
  testInput?: string
}
type Run = { id: string; flowName: string; status: string; duration: string; cost: string; time: string; input: string; output: string; steps: { title: string; type: string; output: string }[] }
type DashboardData = {
  metrics: { totalRuns: number; successRate: number; averageDuration: number; estimatedCost: number }
  chart: number[]
  flows: Flow[]
  runs: Run[]
}

const fallback: DashboardData = {
  metrics: { totalRuns: 0, successRate: 0, averageDuration: 0, estimatedCost: 0 },
  chart: [], flows: [], runs: [],
}

const stepTypes = ['Agent', 'Tool']

function App() {
  const [data, setData] = useState<DashboardData>(fallback)
  const [view, setView] = useState<'dashboard' | 'flows' | 'settings'>('dashboard')
  const [selectedFlow, setSelectedFlow] = useState<Flow | null>(null)
  const [showCreateFlow, setShowCreateFlow] = useState(false)
  const [flowName, setFlowName] = useState('')
  const [testPayload, setTestPayload] = useState('Insert Input')
  const [feedback, setFeedback] = useState<{ type: 'success' | 'error'; message: string } | null>(null)
  const [backendStatus, setBackendStatus] = useState<'online' | 'offline'>('offline')
  const [draggedStep, setDraggedStep] = useState<string | null>(null)
  const [testOutput, setTestOutput] = useState('Waiting for a test run')
  const [pendingTool, setPendingTool] = useState<FlowStep | null>(null)
  const [generatingStepId, setGeneratingStepId] = useState<string | null>(null)
  const [generationPrompt, setGenerationPrompt] = useState('')
  const [generationError, setGenerationError] = useState('')
  const [isGenerating, setIsGenerating] = useState(false)

  const load = async () => {
    try {
      const dashboardResponse = await fetch('/api/dashboard')
      if (!dashboardResponse.ok) throw new Error('Backend unavailable')
      setData(await dashboardResponse.json())
      setBackendStatus('online')
    } catch {
      setBackendStatus('offline')
    }
  }

  useEffect(() => { void load() }, [])

  useEffect(() => {
    if (view === 'flows') void loadFlows()
  }, [view])

  const loadFlows = async () => {
    try {
      const response = await fetch(`/api/flows?ts=${Date.now()}`, { cache: 'no-store' })
      if (!response.ok) throw new Error('Could not load flows')
      const flows: Flow[] = await response.json()
      setData(current => ({ ...current, flows }))
      setBackendStatus('online')
    } catch {
      setBackendStatus('offline')
    }
  }

  const openFlow = (flow: Flow) => {
    setSelectedFlow(structuredClone(flow))
  }

  const createFlow = async (event: React.FormEvent) => {
    event.preventDefault()
    const name = flowName.trim()
    if (!name) return
    try {
      const response = await fetch('/api/flows', {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ name }),
      })
      const payload = await response.json()
      if (!response.ok) throw new Error(payload.detail ?? 'Could not create flow')
      setShowCreateFlow(false)
      setFlowName('')
      setFeedback({ type: 'success', message: `Flow “${payload.name}” created` })
      await load()
      openFlow(payload)
    } catch (error) {
      setFeedback({ type: 'error', message: error instanceof Error ? error.message : 'Could not create flow' })
    }
  }

  const saveFlow = async () => {
    if (!selectedFlow) return
    try {
      const response = await fetch(`/api/flows/${selectedFlow.id}`, {
        method: 'PUT', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ name: selectedFlow.name, model: selectedFlow.model ?? 'Local deterministic', steps: selectedFlow.steps }),
      })
      if (!response.ok) throw new Error('Could not save flow')
      setFeedback({ type: 'success', message: 'Flow saved' })
      await load()
    } catch (error) {
      setFeedback({ type: 'error', message: error instanceof Error ? error.message : 'Could not save flow' })
    }
  }

  const addProposedTool = async () => {
    if (!selectedFlow || !pendingTool) return
    if (selectedFlow.steps.some(step => step.functionName === pendingTool.functionName)) {
      setFeedback({ type: 'error', message: `A tool named ${pendingTool.functionName} already exists in this flow.` })
      return
    }
    const updatedFlow = { ...selectedFlow, steps: [...selectedFlow.steps, pendingTool] }
    try {
      const response = await fetch(`/api/flows/${selectedFlow.id}`, {
        method: 'PUT', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ name: updatedFlow.name, model: updatedFlow.model ?? 'Local deterministic', steps: updatedFlow.steps }),
      })
      const result = await response.json()
      if (!response.ok) throw new Error(result.detail ?? 'Could not add proposed tool')
      setSelectedFlow(updatedFlow)
      setPendingTool(null)
      setFeedback({ type: 'success', message: `${pendingTool.title} added to the flow.` })
      await load()
    } catch (error) {
      setFeedback({ type: 'error', message: error instanceof Error ? error.message : 'Could not add proposed tool' })
    }
  }

  const addStep = (type: string) => {
    if (!selectedFlow) return
    if (type === 'Agent' && selectedFlow.steps.some(step => step.type === 'Agent')) return
    setSelectedFlow({
      ...selectedFlow,
      steps: [...selectedFlow.steps, {
        id: crypto.randomUUID(),
        type,
        title: type === 'Tool' ? 'My custom tool' : 'Tool-routing agent',
        prompt: type === 'Agent' ? 'Choose the best available tool for each request. If none fits, propose a new tool for review.' : '',
        functionName: type === 'Tool' ? 'my_function' : '',
        language: type === 'Tool' ? 'Python' : '',
        description: type === 'Tool' ? 'Describe what this tool does' : '',
        code: type === 'Tool' ? 'def my_function(name):\n    return f"Hello, {name}!"' : '',
      }],
    })
  }

  const updateStep = (id: string, patch: Partial<FlowStep>) => {
    if (!selectedFlow) return
    setSelectedFlow({ ...selectedFlow, steps: selectedFlow.steps.map(step => step.id === id ? { ...step, ...patch } : step) })
  }

  const generateTool = async (event: React.FormEvent) => {
    event.preventDefault()
    if (!selectedFlow || !generatingStepId) return
    const step = selectedFlow.steps.find(item => item.id === generatingStepId)
    if (!step) return

    setIsGenerating(true)
    setGenerationError('')
    try {
      const response = await fetch('/api/tools/generate', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ prompt: generationPrompt, language: step.language ?? 'Python' }),
      })
      const generated = await response.json()
      if (!response.ok) throw new Error(generated.detail ?? 'Could not generate tool code')
      updateStep(generatingStepId, generated)
      setGeneratingStepId(null)
      setGenerationPrompt('')
      setFeedback({ type: 'success', message: 'AI-generated code added. Review it before running.' })
    } catch (error) {
      setGenerationError(error instanceof Error ? error.message : 'Could not generate tool code')
    } finally {
      setIsGenerating(false)
    }
  }

  const removeStep = (id: string) => {
    if (!selectedFlow) return
    setSelectedFlow({ ...selectedFlow, steps: selectedFlow.steps.filter(step => step.id !== id) })
  }

  const runFlow = async () => {
    if (!selectedFlow) return
    const agentMode = selectedFlow.steps.some(step => step.type === 'Agent')
    setFeedback(null)
    setPendingTool(null)
    setTestOutput('Running test...')
    await saveFlow()
    try {
      const endpoint = agentMode ? 'agent-runs' : 'runs'
      const response = await fetch(`/api/flows/${selectedFlow.id}/${endpoint}`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ input: testPayload, model: selectedFlow.model ?? 'Local deterministic' }),
      })
      const run = await response.json()
      if (!response.ok) throw new Error(run.detail ?? 'Could not run flow')
      const toolProposal = run.output?.toolProposal as FlowStep | undefined
      if (toolProposal) setPendingTool(toolProposal)
      const result = typeof run.output === 'object' && run.output !== null
        ? run.output.output ?? run.output
        : run.output
      const resultText = typeof result === 'object' ? JSON.stringify(result) : String(result)
      const selectedTool = run.output?.toolUsed ?? run.output?.function
      setFeedback({
        type: 'success',
        message: toolProposal
          ? `Agent proposed ${toolProposal.title} for review: ${resultText}`
          : agentMode && selectedTool
            ? `Agent used ${selectedTool}: ${resultText}`
            : agentMode
              ? `Agent response: ${resultText}`
              : `Run completed: ${resultText}`,
      })
      setTestOutput(typeof run.output === 'object' ? JSON.stringify(run.output, null, 2) : String(run.output))
      await load()
    } catch (error) {
      const message = error instanceof Error ? error.message : 'Could not run flow'
      setFeedback({ type: 'error', message })
      setTestOutput(`Error: ${message}`)
    }
  }

  const reorderStep = (targetId: string) => {
    if (!selectedFlow || !draggedStep || draggedStep === targetId) return
    const steps = [...selectedFlow.steps]
    const from = steps.findIndex(step => step.id === draggedStep)
    const to = steps.findIndex(step => step.id === targetId)
    if (from < 0 || to < 0) return
    const [moved] = steps.splice(from, 1)
    steps.splice(to, 0, moved)
    setSelectedFlow({ ...selectedFlow, steps })
    setDraggedStep(null)
  }

  const nav = (
    <aside className="sidebar">
      <div className="brand"><span className="brand-mark">A</span><span>AgentHub</span></div>
      <nav className="nav">
        <button className={`nav-item ${view === 'dashboard' ? 'active' : ''}`} onClick={() => { setView('dashboard'); setSelectedFlow(null) }}><span className="nav-icon">▦</span> Dashboard</button>
        <button className={`nav-item ${view === 'flows' ? 'active' : ''}`} onClick={() => { setSelectedFlow(null); setView('flows'); void loadFlows() }}><span className="nav-icon">⌁</span> Flows</button>
      </nav>
      <button className={`nav-item settings ${view === 'settings' ? 'active' : ''}`} onClick={() => { setView('settings'); setSelectedFlow(null) }}><span className="nav-icon">⚙</span> Settings</button>
    </aside>
  )

  return (
    <main className="app-shell">
      {nav}
      <section className="workspace">
        <header className="topbar">
          <div><span className="eyebrow">Workspace</span><strong>My local workspace</strong></div>
          {view === 'flows' ? <button className="primary-button" onClick={() => setShowCreateFlow(true)}>＋ New flow</button> : <span className={`backend-status ${backendStatus}`}><i /> API {backendStatus}</span>}
        </header>
        <div className="content">
          {feedback && <div className={`feedback ${feedback.type}`} role="status"><span>{feedback.type === 'success' ? '✓' : '!'}</span>{feedback.message}<button aria-label="Dismiss" onClick={() => setFeedback(null)}>✕</button></div>}

          {selectedFlow ? (
            <section className="editor-page">
              <div className="editor-heading"><div><button className="back-button" onClick={() => setSelectedFlow(null)}>← All flows</button><h1>{selectedFlow.name}</h1></div><div className="editor-actions"><button className="secondary-button" onClick={saveFlow}>Save</button><button className="primary-button" onClick={runFlow}>▶ {selectedFlow.steps.some(step => step.type === 'Agent') ? 'Run agent' : 'Test run'}</button></div></div>
              {pendingTool && <section className="proposal-review" aria-label="Proposed tool review"><div className="proposal-heading"><div><h2>{pendingTool.title}</h2><p>{pendingTool.description}</p></div><div><button className="secondary-button" onClick={() => setPendingTool(null)}>Dismiss</button><button className="primary-button" onClick={() => void addProposedTool()}>Add to flow</button></div></div><p className="proposal-function">Function: <code>{pendingTool.functionName}</code></p><pre>{pendingTool.code}</pre></section>}
              <AgentPanel flow={selectedFlow} updateStep={updateStep} />
              <div className="editor-layout">
                <aside className="step-palette"><h3>Nodes</h3>{stepTypes.map(type => <button key={type} draggable onDragStart={event => { event.dataTransfer.setData('application/x-step-type', type); event.dataTransfer.effectAllowed = 'copy' }} onClick={() => addStep(type)} disabled={type === 'Agent' && selectedFlow.steps.some(step => step.type === 'Agent')}><b>{type === 'Agent' ? '✦' : '⌘'}</b><span>{type}<small>{type === 'Agent' ? 'Route requests to tools' : 'Run custom code'}</small></span></button>)}</aside>
                <div className="canvas" onDragOver={event => event.preventDefault()} onDrop={event => { const type = event.dataTransfer.getData('application/x-step-type'); if (type) addStep(type) }}><div className="canvas-start">▶ Start</div>{selectedFlow.steps.map((step, index) => <div className={`canvas-node ${step.type === 'Tool' ? 'tool-node' : ''}`} key={step.id} draggable onDragStart={() => setDraggedStep(step.id)} onDragOver={event => event.preventDefault()} onDrop={event => { event.stopPropagation(); reorderStep(step.id) }}><div className="node-number">{index + 1}</div><div className="node-heading"><span className="node-kind">{step.type === 'Tool' ? '⌘' : step.type === 'Prompt' ? 'T' : '◆'}</span><input aria-label="Step name" value={step.title} onChange={event => updateStep(step.id, { title: event.target.value })} /></div>{step.type === 'Prompt' && <textarea aria-label="Prompt" value={step.prompt ?? ''} onChange={event => updateStep(step.id, { prompt: event.target.value })} placeholder="Prompt" />}{step.type === 'Tool' && <><div className="tool-fields"><label>Function name<input value={step.functionName ?? ''} onChange={event => updateStep(step.id, { functionName: event.target.value })} /></label><label>Language<select value={step.language ?? 'Python'} onChange={event => updateStep(step.id, { language: event.target.value })}><option>Python</option><option>JavaScript</option></select></label></div><label className="code-label">Description<input value={step.description ?? ''} onChange={event => updateStep(step.id, { description: event.target.value })} /></label><div className="code-heading"><label className="code-label">Tool code</label><button type="button" className="secondary-button generate-button" onClick={() => { setGeneratingStepId(step.id); setGenerationPrompt(''); setGenerationError('') }}>✦ Generate using AI</button></div><textarea className="code-editor" aria-label="Tool code" value={step.code ?? ''} onChange={event => updateStep(step.id, { code: event.target.value })} spellCheck={false} /></>}<button className="remove-step" onClick={() => removeStep(step.id)}>Remove</button></div>)}<div className="canvas-output">■ Output</div></div>
                <aside className="test-panel"><h3>Test input</h3><textarea aria-label="Test input" className="test-payload" value={testPayload} onChange={event => setTestPayload(event.target.value)} spellCheck={false} /><button className="primary-button run-button" onClick={runFlow}>{selectedFlow.steps.some(step => step.type === 'Agent') ? 'Run agent' : 'Run & test'}</button><h3>Result</h3><div className="test-output"><pre>{testOutput}</pre></div></aside>
              </div>
            </section>
          ) : view === 'dashboard' ? (
            <Dashboard data={data} openFlow={openFlow} setView={setView} />
          ) : view === 'flows' ? (
            <Flows data={data} openFlow={openFlow} setShowCreateFlow={setShowCreateFlow} />
          ) : (
            <Settings />
          )}

          {showCreateFlow && <div className="modal-backdrop"><div className="modal"><header className="modal-header"><h2>Create new flow</h2><button className="close-button" onClick={() => setShowCreateFlow(false)}>✕</button></header><form className="modal-content" onSubmit={createFlow}><div className="form-field"><label htmlFor="flowName">Flow name</label><input id="flowName" value={flowName} onChange={event => setFlowName(event.target.value)} required autoFocus /></div>{feedback?.type === 'error' && <div className="feedback error modal-error">{feedback.message}</div>}<footer className="modal-footer"><button type="button" className="secondary-button" onClick={() => setShowCreateFlow(false)}>Cancel</button><button type="submit" className="primary-button">Create flow</button></footer></form></div></div>}
          {generatingStepId && <div className="modal-backdrop"><section className="modal ai-modal" role="dialog" aria-modal="true" aria-labelledby="generate-title"><header className="modal-header"><h2 id="generate-title">Generate tool with AI</h2><button className="close-button" aria-label="Close" onClick={() => setGeneratingStepId(null)}>✕</button></header><form className="modal-content" onSubmit={generateTool}><div className="form-field"><label htmlFor="generationPrompt">What should this tool do?</label><textarea id="generationPrompt" value={generationPrompt} onChange={event => setGenerationPrompt(event.target.value)} placeholder="Example: Validate an email address and return whether it is valid, with a reason." required minLength={8} maxLength={4000} autoFocus /><small>Your prompt is sent to Gemini to generate code. Review the result before running it.</small></div>{generationError && <div className="feedback error modal-error" role="alert">{generationError}</div>}<footer className="modal-footer"><button type="button" className="secondary-button" onClick={() => setGeneratingStepId(null)}>Cancel</button><button type="submit" className="primary-button" disabled={isGenerating || generationPrompt.trim().length < 8}>{isGenerating ? 'Generating…' : 'Generate code'}</button></footer></form></section></div>}
        </div>
      </section>
    </main>
  )
}

function AgentPanel({ flow, updateStep }: { flow: Flow; updateStep: (id: string, patch: Partial<FlowStep>) => void }) {
  const agent = flow.steps.find(step => step.type === 'Agent')
  if (!agent) return null
  const tools = flow.steps.filter(step => step.type === 'Tool' && (step.language ?? 'Python') === 'Python')

  return <section className="agent-panel"><div className="agent-panel-heading"><span className="agent-mark">✦</span><div><strong>{agent.title}</strong><small>Instruction-following agent</small></div><b>{tools.length} tools</b></div><label className="agent-instructions">Instructions<textarea value={agent.prompt ?? ''} onChange={event => updateStep(agent.id, { prompt: event.target.value })} /></label><div className="agent-tool-list"><h3>Available tools</h3>{tools.length ? tools.map(tool => <div className="agent-tool-row" key={tool.id}><span>⌘</span><div><strong>{tool.title}</strong><small>{tool.description || tool.functionName}</small></div></div>) : <p>No tools connected yet</p>}</div></section>
}

function Dashboard({ data, openFlow, setView }: { data: DashboardData; openFlow: (flow: Flow) => void; setView: (view: 'dashboard' | 'flows' | 'settings') => void }) {
  return <><div className="page-heading"><div><h1>Dashboard</h1><p>A quick overview of your agents and recent activity.</p></div></div><div className="metrics"><Metric label="Total runs" value={data.metrics.totalRuns.toLocaleString()} detail="All local runs" /><Metric label="Success rate" value={`${data.metrics.successRate}%`} detail="Across all flows" /><Metric label="Avg. duration" value={`${data.metrics.averageDuration}s`} detail="No runs yet" /><Metric label="Est. cost" value={`$${data.metrics.estimatedCost.toFixed(2)}`} detail="This month" /></div><div className="dashboard-grid"><article className="panel"><div className="panel-heading"><div><h2>Run activity</h2><p>Runs over the last 12 days</p></div></div><div className="empty-state">No run activity yet</div></article><article className="panel active-flows"><h2>Active flows</h2><p>Your most used agents</p>{data.flows.length ? <div className="flow-list">{data.flows.map(flow => <button className="flow-row flow-row-button" key={flow.id} onClick={() => openFlow(flow)}><span className={`flow-icon ${flow.tone}`}>⌁</span><span className="flow-name"><strong>{flow.name}</strong><small>{flow.runs} runs</small></span><b>{flow.success}%</b></button>)}</div> : <div className="empty-state">No active flows</div>}<button className="text-button" onClick={() => setView('flows')}>View all flows →</button></article></div></>
}

function Metric({ label, value, detail }: { label: string; value: string; detail: string }) { return <article className="metric-card"><div className="metric-label">{label}</div><strong>{value}</strong><small>{detail}</small></article> }

function Flows({ data, openFlow, setShowCreateFlow }: { data: DashboardData; openFlow: (flow: Flow) => void; setShowCreateFlow: (value: boolean) => void }) { return <><div className="page-heading"><div><h1>Flows</h1><p>Build and test local agent workflows.</p></div></div>{data.flows.length ? <div className="flows-grid">{data.flows.map(flow => <button className="flow-card" key={flow.id} onClick={() => openFlow(flow)}><span className="flow-card-icon">⌁</span><span><strong>{flow.name}</strong><small>{flow.steps?.length ?? 0} steps · {flow.runs} runs</small></span><b>Open →</b></button>)}</div> : <div className="panel large-empty"><span>⌁</span><h2>No flows yet</h2><p>Create your first local workflow.</p><button className="primary-button" onClick={() => setShowCreateFlow(true)}>＋ New flow</button></div>}</> }

function Settings() { return <><div className="page-heading"><div><h1>Settings</h1><p>Local workspace configuration.</p></div></div><article className="panel settings-card"><h2>Workspace</h2><div className="form-field"><label>Workspace name</label><input defaultValue="My local workspace" /></div><div className="form-field"><label>Execution mode</label><input value="Local mock execution" readOnly /></div></article></> }

export default App
