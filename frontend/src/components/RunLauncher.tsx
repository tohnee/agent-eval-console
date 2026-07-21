import { useMemo, useState } from 'react'
import { AlertTriangle, BadgeCheck, FlaskConical, LoaderCircle, Play, SlidersHorizontal } from 'lucide-react'
import { api } from '../api'
import type { Benchmark, Profile, ProfileComponent, Provider } from '../types'

type CustomComponent = ProfileComponent & { enabled: boolean }

export function RunLauncher({
  profiles, providers, benchmarks, onStarted,
}: {
  profiles: Profile[]
  providers: Provider[]
  benchmarks: Benchmark[]
  onStarted: (id: string) => Promise<void>
}) {
  const [mode, setMode] = useState<'preset' | 'custom'>('preset')
  const [profileId, setProfileId] = useState(profiles.find((p) => p.id === 'pilot')?.id ?? profiles[0]?.id)
  const [selected, setSelected] = useState(() => providers.filter((p) => p.enabled).map((p) => p.id))
  const [simulatorId, setSimulatorId] = useState(providers.find((p) => p.slot === 'gpt')?.id ?? '')
  const [judgeId, setJudgeId] = useState(providers.find((p) => p.slot === 'gpt')?.id ?? '')
  const [dryRun, setDryRun] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [custom, setCustom] = useState<CustomComponent[]>(() => benchmarks.map((b) => ({
    id: b.id, tasks: Math.min(8, b.full_task_count), repeats: 1, seed: 20260718,
    weight: 0, harness: b.harness, enabled: ['deep_swe', 'terminal_bench_2_1'].includes(b.id),
  })))
  const profile = profiles.find((item) => item.id === profileId)
  const components = mode === 'preset' ? profile?.benchmarks ?? [] : custom.filter((item) => item.enabled)
  const estimatedTasks = useMemo(
    () => components.reduce((sum, item) => sum + item.tasks * item.repeats, 0) * selected.length,
    [components, selected],
  )
  const needsTau = components.some((item) => item.id === 'tau3_banking')
  const needsJudge = components.some((item) => item.id === 'swe_atlas_qna')

  const updateCustom = (id: string, patch: Partial<CustomComponent>) => {
    setCustom((items) => items.map((item) => item.id === id ? { ...item, ...patch } : item))
  }

  const launch = async () => {
    setBusy(true); setError('')
    try {
      const result = await api.startRun({
        profile_id: mode === 'preset' ? profileId : 'custom',
        components: mode === 'custom' ? components : null,
        provider_ids: selected,
        simulator_provider_id: simulatorId || null,
        judge_provider_id: judgeId || null,
        dry_run: dryRun,
      })
      await onStarted(result.id)
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : '无法启动评测')
    } finally { setBusy(false) }
  }

  return <div className="launcher">
    <div className="mode-switch">
      <button className={mode === 'preset' ? 'active' : ''} onClick={() => setMode('preset')}><BadgeCheck size={15} />预设协议</button>
      <button className={mode === 'custom' ? 'active' : ''} onClick={() => setMode('custom')}><SlidersHorizontal size={15} />自定义低预算</button>
    </div>

    {mode === 'preset' ? <>
      <div className="profile-picker">
        {profiles.map((item) => <button key={item.id} className={profileId === item.id ? 'active' : ''} onClick={() => setProfileId(item.id)}>
          <span>{item.name}</span><small>{item.description}</small>
          <strong>{item.compliance.protocol_complete ? 'AA 公开协议 100%' : `约 ${item.estimated_attempts_per_model} task-runs / 模型`}</strong>
        </button>)}
      </div>
      {profile?.compliance.protocol_complete && <div className="compliance-banner"><BadgeCheck size={18} /><div><strong>AA v1.2 公开 benchmark 协议：100%</strong><span>321 个公开任务 · 963 次尝试/模型 · 三组件等权；不代表 AA 官方基础设施或官方名次。</span></div></div>}
    </> : <div className="custom-plan">
      <div className="custom-plan-head"><strong>选择 benchmark 与预算</strong><span>相同 seed 对所有模型配对；未填写权重时自动等权。</span></div>
      {custom.map((item) => { const benchmark = benchmarks.find((b) => b.id === item.id)!; return <div className={`custom-row ${item.enabled ? 'enabled' : ''}`} key={item.id}>
        <label><input type="checkbox" checked={item.enabled} onChange={(e) => updateCustom(item.id, { enabled: e.target.checked })} /><span><strong>{benchmark.name}</strong><small>最多 {benchmark.full_task_count} tasks</small></span></label>
        <label>任务<input type="number" min={1} max={benchmark.full_task_count} value={item.tasks} disabled={!item.enabled} onChange={(e) => updateCustom(item.id, { tasks: Number(e.target.value) })} /></label>
        <label>重复<select value={item.repeats} disabled={!item.enabled} onChange={(e) => updateCustom(item.id, { repeats: Number(e.target.value) })}><option value={1}>1×</option><option value={2}>2×</option><option value={3}>3×</option></select></label>
        <label>Harness<select value={item.harness} disabled={!item.enabled} onChange={(e) => updateCustom(item.id, { harness: e.target.value })}>{benchmark.supported_harnesses.map((h) => <option key={h}>{h}</option>)}</select></label>
      </div>})}
    </div>}

    <section className="launch-section"><div className="section-label">参与模型</div><div className="model-check-grid">
      {providers.filter((p) => p.enabled).map((provider) => <label key={provider.id} className={selected.includes(provider.id) ? 'selected' : ''}>
        <input type="checkbox" checked={selected.includes(provider.id)} onChange={(event) => setSelected((current) => event.target.checked ? [...current, provider.id] : current.filter((id) => id !== provider.id))} />
        <span className={`model-monogram model-${provider.slot}`}>{provider.display_name.slice(0, 1)}</span><span><strong>{provider.display_name}</strong><small>{provider.has_key ? '密钥已配置' : '缺少密钥'}</small></span>
      </label>)}
    </div></section>

    {(needsTau || needsJudge) && <section className="launch-section fixed-services">
      {needsTau && <div className="simulator-line"><div><div className="section-label">τ³ 固定用户模拟器</div><p>所有候选模型共享，避免对话另一端成为混杂变量。</p></div><select value={simulatorId} onChange={(e) => setSimulatorId(e.target.value)}>{providers.map((p) => <option value={p.id} key={p.id}>{p.display_name}</option>)}</select></div>}
      {needsJudge && <div className="simulator-line"><div><div className="section-label">SWE-Atlas 固定 Judge</div><p>必须是上游 grader 可调用的 OpenAI-compatible 模型；所有候选共享，身份写入快照。</p></div><select value={judgeId} onChange={(e) => setJudgeId(e.target.value)}>{providers.map((p) => <option value={p.id} key={p.id}>{p.display_name}</option>)}</select></div>}
    </section>}

    <label className="dry-run-box"><input type="checkbox" checked={dryRun} onChange={(e) => setDryRun(e.target.checked)} /><FlaskConical size={18} /><span><strong>只做计划预览</strong><small>锁定数据集并生成命令，不调用模型 API。</small></span></label>
    {(profileId === 'full' || profileId === 'aa_v1_2_full') && mode === 'preset' && <div className="budget-warning"><AlertTriangle size={17} /><span>全量模式成本很高；建议先运行 Pilot 或 AA 低预算样本。</span></div>}
    {error && <div className="form-message error"><AlertTriangle size={15} />{error}</div>}
    <footer className="launcher-footer"><span>{selected.length} 个模型 · {estimatedTasks} 次 task-attempt · 串行执行</span><button className="primary-button" onClick={launch} disabled={busy || selected.length === 0 || components.length === 0}>{busy ? <LoaderCircle className="spin" size={16} /> : <Play size={16} />}{dryRun ? '生成评测计划' : '开始自动评测'}</button></footer>
  </div>
}
