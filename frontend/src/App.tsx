import { useCallback, useEffect, useMemo, useState } from 'react'
import {
  Activity,
  BarChart3,
  BadgeCheck,
  BookOpenCheck,
  Boxes,
  Check,
  ChevronRight,
  CircleDollarSign,
  Clock3,
  Code2,
  Database,
  Download,
  Gauge,
  KeyRound,
  LayoutDashboard,
  LoaderCircle,
  Menu,
  Play,
  RefreshCw,
  RotateCcw,
  ServerCog,
  Settings,
  ShieldCheck,
  SquareTerminal,
  TestTube2,
  X,
} from 'lucide-react'
import { api } from './api'
import { LeaderboardTable } from './components/LeaderboardTable'
import { Modal } from './components/Modal'
import { ProviderEditor } from './components/ProviderEditor'
import { RunLauncher } from './components/RunLauncher'
import type { Benchmark, DownloadJob, Leaderboard, Profile, Provider, Run } from './types'

type View = 'dashboard' | 'models' | 'datasets' | 'runs' | 'methodology'

const navItems: Array<{ id: View; label: string; icon: typeof Gauge }> = [
  { id: 'dashboard', label: '总览与排行榜', icon: LayoutDashboard },
  { id: 'models', label: '模型与 API', icon: KeyRound },
  { id: 'datasets', label: '评测集', icon: Database },
  { id: 'runs', label: '运行记录', icon: Activity },
  { id: 'methodology', label: '评测方法', icon: BookOpenCheck },
]

const statusText: Record<string, string> = {
  queued: '排队中', running: '运行中', completed: '已完成', completed_with_errors: '完成，有错误',
  planned: '计划已生成', cancelling: '正在取消', cancelled: '已取消', failed: '失败',
}

function formatDate(value?: string | null) {
  if (!value) return '—'
  return new Intl.DateTimeFormat('zh-CN', { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' }).format(new Date(value))
}

function App() {
  const [view, setView] = useState<View>('dashboard')
  const [providers, setProviders] = useState<Provider[]>([])
  const [benchmarks, setBenchmarks] = useState<Benchmark[]>([])
  const [profiles, setProfiles] = useState<Profile[]>([])
  const [runs, setRuns] = useState<Run[]>([])
  const [downloads, setDownloads] = useState<DownloadJob[]>([])
  const [leaderboard, setLeaderboard] = useState<Leaderboard>({ run: null, rows: [], benchmarks: [] })
  const [selectedRunId, setSelectedRunId] = useState<string | undefined>()
  const [providerModal, setProviderModal] = useState(false)
  const [runModal, setRunModal] = useState(false)
  const [sidebar, setSidebar] = useState(false)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [preparing, setPreparing] = useState('')

  const reload = useCallback(async (runId?: string) => {
    try {
      const [providerData, benchmarkData, profileData, runData, downloadData, leaderboardData] = await Promise.all([
        api.providers(), api.benchmarks(), api.profiles(), api.runs(), api.downloads(), api.leaderboard(runId ?? selectedRunId),
      ])
      setProviders(providerData)
      setBenchmarks(benchmarkData)
      setProfiles(profileData)
      setRuns(runData)
      setDownloads(downloadData)
      setLeaderboard(leaderboardData)
      setError('')
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : '无法连接后端')
    } finally {
      setLoading(false)
    }
  }, [selectedRunId])

  useEffect(() => { void reload() }, [reload])

  useEffect(() => {
    const source = new EventSource('/api/events')
    source.addEventListener('update', () => void reload())
    return () => source.close()
  }, [reload])

  const activeRun = runs.find((run) => ['queued', 'running', 'cancelling'].includes(run.status))
  const configuredModels = providers.filter((provider) => provider.has_key).length
  const readyDatasets = benchmarks.filter((benchmark) => benchmark.dataset.status === 'ready').length
  const totalCost = leaderboard.rows.reduce((sum, row) => sum + row.cost_usd, 0)
  const progress = useMemo(() => {
    if (!activeRun) return { done: 0, total: 0, percent: 0 }
    const total = Object.values(activeRun.counts).reduce((sum, value) => sum + value, 0)
    const done = total - (activeRun.counts.queued ?? 0) - (activeRun.counts.running ?? 0)
    return { done, total, percent: total ? Math.round((done / total) * 100) : 0 }
  }, [activeRun])

  const chooseView = (next: View) => { setView(next); setSidebar(false) }
  const selectRun = async (id: string) => {
    setSelectedRunId(id)
    await reload(id)
    setView('dashboard')
  }
  const prepareDataset = async (id: string) => {
    setPreparing(id)
    setError('')
    try { await api.prepareBenchmark(id); await reload() }
    catch (cause) { setError(cause instanceof Error ? cause.message : '下载失败') }
    finally { setPreparing('') }
  }
  const startDownload = async (profileId: string, mode: 'selected' | 'full') => {
    setError('')
    try { await api.startDownload({ profile_id: profileId, mode }); await reload() }
    catch (cause) { setError(cause instanceof Error ? cause.message : '无法创建下载任务') }
  }

  return (
    <div className="app-shell">
      <aside className={`sidebar ${sidebar ? 'open' : ''}`}>
        <div className="brand">
          <div className="brand-mark"><Code2 size={20} /></div>
          <div><strong>EvalForge</strong><span>Agent Benchmark Lab</span></div>
          <button className="mobile-close" onClick={() => setSidebar(false)}><X size={18} /></button>
        </div>
        <nav className="main-nav">
          <div className="nav-label">控制台</div>
          {navItems.map((item) => {
            const Icon = item.icon
            return <button key={item.id} className={view === item.id ? 'active' : ''} onClick={() => chooseView(item.id)}><Icon size={18} /><span>{item.label}</span>{item.id === 'models' && configuredModels < 4 && <em>{configuredModels}/4</em>}</button>
          })}
        </nav>
        <div className="sidebar-run-state">
          <div className="run-state-head"><span className={`pulse-dot ${activeRun ? '' : 'idle'}`} />{activeRun ? 'Worker 正在执行' : 'Worker 空闲'}</div>
          {activeRun ? <>
            <strong>{activeRun.name}</strong>
            <div className="mini-progress"><span style={{ width: `${progress.percent}%` }} /></div>
            <small>{progress.done} / {progress.total} jobs · {progress.percent}%</small>
          </> : <p>默认串行运行，便于控费并减少不同 API 限流造成的偏差。</p>}
        </div>
        <div className="sidebar-footer"><ShieldCheck size={16} /><span>Local-first<br /><small>keys encrypted at rest</small></span></div>
      </aside>

      {sidebar && <div className="sidebar-scrim" onClick={() => setSidebar(false)} />}
      <main className="main-content">
        <header className="topbar">
          <button className="mobile-menu" onClick={() => setSidebar(true)}><Menu size={20} /></button>
          <div className="breadcrumb"><span>EvalForge</span><ChevronRight size={14} /><strong>{navItems.find((item) => item.id === view)?.label}</strong></div>
          <div className="topbar-actions">
            <span className="live-chip"><span />实时同步</span>
            <button className="icon-button" onClick={() => void reload()} title="刷新"><RefreshCw size={17} /></button>
            <button className="secondary-button compact" onClick={() => setProviderModal(true)}><Settings size={16} />配置模型</button>
            <button className="primary-button compact" onClick={() => setRunModal(true)}><Play size={16} />新评测</button>
          </div>
        </header>

        <div className="page">
          {error && <div className="global-error"><ServerCog size={18} /><span>{error}</span><button onClick={() => void reload()}>重试</button></div>}
          {loading ? <LoadingState /> : (
            <>
              {view === 'dashboard' && <Dashboard leaderboard={leaderboard} configured={configuredModels} readyDatasets={readyDatasets} totalDatasets={benchmarks.length} totalCost={totalCost} activeRun={activeRun} progress={progress} onRun={() => setRunModal(true)} onConfigure={() => setProviderModal(true)} />}
              {view === 'models' && <ModelsPage providers={providers} onConfigure={() => setProviderModal(true)} />}
              {view === 'datasets' && <DatasetsPage benchmarks={benchmarks} downloads={downloads} preparing={preparing} onPrepare={prepareDataset} onDownload={startDownload} />}
              {view === 'runs' && <RunsPage runs={runs} selected={leaderboard.run?.id} onSelect={selectRun} />}
              {view === 'methodology' && <MethodologyPage />}
            </>
          )}
        </div>
      </main>

      {providerModal && <Modal title="模型与官方 API" eyebrow="四个固定评测槽位" wide onClose={() => setProviderModal(false)}><ProviderEditor providers={providers} onChanged={async () => { await reload() }} /></Modal>}
      {runModal && <Modal title="启动自动评测" eyebrow="AA 全量或自定义预算" wide onClose={() => setRunModal(false)}><RunLauncher profiles={profiles} providers={providers} benchmarks={benchmarks} onStarted={async (id) => { setRunModal(false); setSelectedRunId(id); await reload(id); setView('dashboard') }} /></Modal>}
    </div>
  )
}

function LoadingState() {
  return <div className="loading-state"><LoaderCircle className="spin" size={26} /><strong>正在连接评测控制面</strong><span>读取模型、数据集与运行状态…</span></div>
}

function PageHeading({ eyebrow, title, description, action }: { eyebrow: string; title: string; description: string; action?: React.ReactNode }) {
  return <div className="page-heading"><div><div className="eyebrow">{eyebrow}</div><h1>{title}</h1><p>{description}</p></div>{action}</div>
}

function Dashboard({ leaderboard, configured, readyDatasets, totalDatasets, totalCost, activeRun, progress, onRun, onConfigure }: { leaderboard: Leaderboard; configured: number; readyDatasets: number; totalDatasets: number; totalCost: number; activeRun?: Run; progress: {done: number; total: number; percent: number}; onRun: () => void; onConfigure: () => void }) {
  return <>
    <PageHeading eyebrow="Coding + Agent Evaluation" title="模型能力，不靠印象排名" description="固定任务、固定 harness、固定资源上限；从 API 调用到 verifier 结果均可追溯。" action={<button className="primary-button" onClick={onRun}><TestTube2 size={17} />运行评测套件</button>} />
    <section className="metric-grid">
      <MetricCard icon={<Gauge size={19} />} label="当前任务" value={activeRun ? `${progress.percent}%` : '空闲'} sub={activeRun ? `${progress.done}/${progress.total} runner jobs` : '等待新评测'} tone="blue" />
      <MetricCard icon={<KeyRound size={19} />} label="可用模型" value={`${configured} / 4`} sub={configured === 4 ? '全部 API 已配置' : '仍需补充 API key'} tone={configured === 4 ? 'green' : 'amber'} onClick={onConfigure} />
      <MetricCard icon={<Boxes size={19} />} label="数据集锁定" value={`${readyDatasets} / ${totalDatasets}`} sub="commit SHA 可复现" tone="violet" />
      <MetricCard icon={<CircleDollarSign size={19} />} label="所选 Run 成本" value={`$${totalCost.toFixed(2)}`} sub="按 token 单价估算" tone="teal" />
    </section>

    <section className="panel leaderboard-panel">
      <header className="panel-header">
        <div><div className="panel-kicker"><BarChart3 size={15} />综合排行榜</div><h2>{leaderboard.run?.index_name ?? leaderboard.run?.name ?? 'Agent Coding Index'}</h2><p>{leaderboard.run?.protocol === 'aa_coding_agent_v1.2_public' ? 'AA v1.2 公开协议：DeepSWE、Terminal-Bench 2、SWE-Atlas-QnA 三项等权；本地结果不是 AA 官方名次。' : '分数和权重来自该次运行的不可变快照；覆盖不足时只显示临时排名。'}</p></div>
        <div className="panel-meta">{leaderboard.run && <><span className={`status-pill ${leaderboard.run.status}`}>{statusText[leaderboard.run.status] ?? leaderboard.run.status}</span><span>{formatDate(leaderboard.run.created_at)}</span>{!leaderboard.run.dry_run && <a className="download-link" href={`/api/runs/${leaderboard.run.id}/export.csv`}><Download size={15} />CSV</a>}</>}</div>
      </header>
      <LeaderboardTable data={leaderboard} />
      <footer className="table-footnote"><ShieldCheck size={14} /><span>只统计首次尝试的公开 verifier reward。覆盖不足 100% 时标记“临时”，不能作为最终名次。</span></footer>
    </section>

    <section className="insight-grid">
      <div className="panel compact-panel"><div className="panel-kicker"><SquareTerminal size={15} />公平性护栏</div><h3>配对 quartet 执行</h3><p>同一 benchmark、repeat 与 seed 依次跑完四个模型，再进入下一块，降低服务波动和任务抽样偏差。</p><div className="tag-row"><span>相同任务</span><span>相同步数</span><span>禁用 Web</span><span>完整轨迹</span></div></div>
      <div className="panel compact-panel"><div className="panel-kicker"><Clock3 size={15} />预算策略</div><h3>先 Pilot，再 Lean</h3><p>Pilot 用于量出每个 task 的真实 token、时长和失败率。预算只在完整 quartet 边界继续或停止。</p><div className="budget-line"><span>建议预留</span><strong>15%</strong><small>重试与复核</small></div></div>
    </section>
  </>
}

function MetricCard({ icon, label, value, sub, tone, onClick }: { icon: React.ReactNode; label: string; value: string; sub: string; tone: string; onClick?: () => void }) {
  const content = <><div className={`metric-icon ${tone}`}>{icon}</div><div className="metric-copy"><span>{label}</span><strong>{value}</strong><small>{sub}</small></div>{onClick && <ChevronRight className="metric-arrow" size={16} />}</>
  return onClick ? <button className="metric-card interactive" onClick={onClick}>{content}</button> : <div className="metric-card">{content}</div>
}

function ModelsPage({ providers, onConfigure }: { providers: Provider[]; onConfigure: () => void }) {
  return <><PageHeading eyebrow="Provider Matrix" title="模型与 API" description="每个槽位保存官方 endpoint、模型 ID、协议和独立密钥；候选模型不会共享会话或缓存。" action={<button className="primary-button" onClick={onConfigure}><Settings size={16} />编辑配置</button>} />
    <div className="provider-card-grid">{providers.map((provider) => <article className="provider-card" key={provider.id}><header><div className={`model-monogram large model-${provider.slot}`}>{provider.display_name.slice(0, 1)}</div><div><h3>{provider.display_name}</h3><code>{provider.model_id}</code></div><span className={`status-pill ${provider.last_test_status}`}>{provider.last_test_status === 'ok' ? '连接正常' : provider.last_test_status === 'failed' ? '连接失败' : '未测试'}</span></header><dl><div><dt>协议</dt><dd>{provider.api_protocol === 'responses' ? 'Responses API' : 'Chat Completions'}</dd></div><div><dt>Runner 路由</dt><dd>{provider.litellm_prefix}/…</dd></div><div><dt>推理强度</dt><dd>{provider.reasoning_effort}</dd></div><div><dt>密钥</dt><dd>{provider.key_state}</dd></div></dl><div className="endpoint">{provider.api_base}</div><footer><span className={`mini-dot ${provider.last_test_status}`} />{provider.last_test_message || '保存配置后执行连接测试'}</footer></article>)}</div>
    <div className="panel protocol-note"><ShieldCheck size={20} /><div><h3>为什么不把所有模型强制转成同一个 API？</h3><p>GPT‑5.6 使用原生 Responses 路径；OpenAI-compatible 模型走各自兼容端点。统一的是任务环境与 agent contract，而不是牺牲原生 reasoning/tool-call 语义的最低公分母。</p></div></div>
  </>
}

function DatasetsPage({ benchmarks, downloads, preparing, onPrepare, onDownload }: { benchmarks: Benchmark[]; downloads: DownloadJob[]; preparing: string; onPrepare: (id: string) => Promise<void>; onDownload: (profile: string, mode: 'selected' | 'full') => Promise<void> }) {
  const active = downloads.find((job) => ['queued', 'running', 'cancelling'].includes(job.status))
  const bytes = (value: number) => value ? `${(value / 1024 / 1024 / 1024).toFixed(2)} GB` : '—'
  return <><PageHeading eyebrow="Versioned Corpus" title="评测集下载中心" description="可一次下载 AA v1.2 完整公开语料，也可只锁定所选子集；两种模式都记录 commit SHA 与确定性任务清单。" />
    <section className="download-presets">
      <article className="panel download-preset featured"><div className="panel-kicker"><BadgeCheck size={15} />AA v1.2 PUBLIC PROTOCOL</div><h3>完整下载 321 个公开任务</h3><p>DeepSWE 113 + Terminal-Bench 84 + SWE-Atlas-QnA 124。完整 hydration 后可离线读取全部 Git blobs；正式评测每模型 963 次尝试。</p><div className="download-facts"><span>3 datasets</span><span>3 repeats</span><span>等权平均</span><span>协议合规 100%</span></div><button className="primary-button" disabled={Boolean(active)} onClick={() => void onDownload('aa_v1_2_full', 'full')}><Download size={16} />下载 AA 全量公开集</button></article>
      <article className="panel download-preset"><div className="panel-kicker"><CircleDollarSign size={15} />BUDGET MODE</div><h3>只下载低预算样本</h3><p>三个 AA 组件共 32 个确定性任务；用于验证 API、judge、容器与真实单任务成本，不声称 AA 全量结果。</p><div className="download-facts"><span>32 task-runs</span><span>固定 seed</span><span>按需 blobs</span></div><button className="secondary-button" disabled={Boolean(active)} onClick={() => void onDownload('aa_v1_2_sample', 'selected')}><Download size={16} />下载 AA 样本</button></article>
    </section>
    {downloads.length > 0 && <section className="panel download-jobs"><header><strong>下载任务</strong><span>无需 API key · 后台串行执行</span></header>{downloads.slice(0, 5).map((job) => { const pct = job.total_items ? Math.round(job.completed_items / job.total_items * 100) : 0; return <div className="download-job" key={job.id}><div><strong>{job.name}</strong><small>{job.current_item ? `正在处理 ${job.current_item}` : job.error_message || formatDate(job.created_at)}</small></div><span className={`status-pill ${job.status}`}>{statusText[job.status] ?? job.status}</span><div className="job-progress"><span><i style={{ width: `${pct}%` }} /></span><small>{job.completed_items}/{job.total_items}</small></div><code>{bytes(job.bytes_on_disk)}</code></div>})}</section>}
    <div className="dataset-list">{benchmarks.map((benchmark) => <article className="dataset-card" key={benchmark.id}><div className={`dataset-icon type-${benchmark.category}`}>{benchmark.category === 'agent' ? <Activity size={21} /> : benchmark.category === 'harness_ablation' ? <RotateCcw size={21} /> : <Code2 size={21} />}</div><div className="dataset-main"><header><h3>{benchmark.name}</h3>{benchmark.aa_v1_2 && <span className="aa-tag">AA v1.2</span>}<span className={`status-pill ${benchmark.dataset.status}`}>{benchmark.dataset.status === 'ready' ? benchmark.dataset.complete ? '全量已缓存' : '已锁定' : benchmark.dataset.status === 'error' ? '异常' : '待下载'}</span></header><p>{benchmark.description}</p><div className="dataset-tags"><span>{benchmark.full_task_count} tasks</span><span>{benchmark.runner}</span><span>{benchmark.harness}</span><span>{benchmark.license}</span>{benchmark.requires_judge && <span>固定 judge</span>}</div><div className="revision"><code>{benchmark.dataset.revision ? benchmark.dataset.revision.slice(0, 16) : benchmark.ref}</code><span>{benchmark.dataset.prepared_at ? `${bytes(benchmark.dataset.bytes_on_disk ?? 0)} · 锁定于 ${formatDate(benchmark.dataset.prepared_at)}` : '下载时解析并锁定 commit SHA'}</span></div></div><div className="dataset-actions"><a href={benchmark.source_url} target="_blank" rel="noreferrer">官方源</a><button className="secondary-button" disabled={preparing === benchmark.id} onClick={() => void onPrepare(benchmark.id)}>{preparing === benchmark.id ? <LoaderCircle className="spin" size={15} /> : benchmark.dataset.status === 'ready' ? <Check size={15} /> : <Download size={15} />}{benchmark.dataset.status === 'ready' ? '已准备' : '仅锁定此集'}</button></div></article>)}</div>
  </>
}

function RunsPage({ runs, selected, onSelect }: { runs: Run[]; selected?: string; onSelect: (id: string) => Promise<void> }) {
  return <><PageHeading eyebrow="Audit Trail" title="运行记录" description="每次运行保存 profile、模型配置快照、dataset SHA、runner 版本、命令、日志和 task reward。" />
    <section className="panel run-table-panel"><div className="table-scroll"><table className="runs-table"><thead><tr><th>名称</th><th>档位</th><th>状态</th><th>进度</th><th>创建时间</th><th /></tr></thead><tbody>{runs.length === 0 ? <tr><td colSpan={6} className="empty-row">尚无运行记录</td></tr> : runs.map((run) => { const total = Object.values(run.counts).reduce((a, b) => a + b, 0); const done = total - (run.counts.queued ?? 0) - (run.counts.running ?? 0); return <tr key={run.id} className={selected === run.id ? 'selected' : ''}><td><strong>{run.name}</strong><small>{run.id.slice(0, 8)}</small></td><td><span className="profile-chip">{run.profile_id}</span>{run.dry_run && <span className="profile-chip dry">预览</span>}</td><td><span className={`status-pill ${run.status}`}>{statusText[run.status] ?? run.status}</span></td><td><div className="run-progress"><span><i style={{ width: `${total ? (done / total) * 100 : 0}%` }} /></span><small>{done}/{total}</small></div></td><td>{formatDate(run.created_at)}</td><td><button className="secondary-button compact" onClick={() => void onSelect(run.id)}>查看榜单<ChevronRight size={14} /></button></td></tr> })}</tbody></table></div></section>
  </>
}

function MethodologyPage() {
  return <><PageHeading eyebrow="Reproducibility Contract" title="评测方法与解释边界" description="这个站点参考 Artificial Analysis 的信息密度与分榜思路，但不声称复刻其私有运行基础设施或官方名次。" />
    <div className="method-grid"><section className="panel method-card"><span className="method-number">01</span><h3>AA v1.2 公开协议</h3><p>全量档严格使用三个公开组件、321 个不同任务、每组件三次重复；每模型共 963 次 task-attempt。</p><ul><li>DeepSWE：113 × 3</li><li>Terminal-Bench 2：84 × 3</li><li>SWE-Atlas-QnA：124 × 3</li></ul></section><section className="panel method-card"><span className="method-number">02</span><h3>如何计分</h3><p>每个组件汇总所有 repeat 的二元 pass@1，再对三个组件做简单等权平均。权重来自运行快照，不随后续配置变化。</p><ul><li>三项各 1/3</li><li>不取多次最好成绩</li><li>Wilson 95% 区间</li></ul></section><section className="panel method-card"><span className="method-number">03</span><h3>Agent 与 Judge</h3><p>榜单行代表模型、API、agent harness 和设置的组合，而非裸模型。SWE-Atlas 使用所有候选共享的固定 judge，其身份记录在快照中。</p><ul><li>同任务与 seed 配对</li><li>网络只放行模型端点</li><li>OpenCode 可作统一 harness 变体</li></ul></section><section className="panel method-card"><span className="method-number">04</span><h3>声明边界</h3><p>“协议 100%”只表示公开任务数、重复次数和计分公式完全匹配。AA 未公开的基础设施、运行补丁与内部质量控制无法宣称复刻。</p><ul><li>不是 AA 官方分数</li><li>子集只用于选型</li><li>commit / runner / 命令可追溯</li></ul></section></div>
    <section className="panel source-panel"><div><h3>已核对的官方实现</h3><p>运行器版本已固定在镜像参数中；升级 runner 或数据集后应新建基线。</p></div><div className="source-links"><a href="https://github.com/datacurve-ai/deep-swe" target="_blank" rel="noreferrer">DeepSWE</a><a href="https://github.com/harbor-framework/terminal-bench-2-1" target="_blank" rel="noreferrer">Terminal-Bench 2.1</a><a href="https://github.com/sierra-research/tau2-bench" target="_blank" rel="noreferrer">τ³-bench</a><a href="https://opencode.ai/docs/cli/" target="_blank" rel="noreferrer">OpenCode CLI</a><a href="https://artificialanalysis.ai/methodology/coding-agents-benchmarking" target="_blank" rel="noreferrer">AA Methodology</a></div></section>
  </>
}

export default App
