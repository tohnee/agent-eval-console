import { ArrowDown, ArrowUp, Minus, ShieldCheck } from 'lucide-react'
import type { Leaderboard, LeaderboardRow } from '../types'

const benchmarkColumns = [
  { id: 'deep_swe', short: 'DeepSWE', suffix: '45%' },
  { id: 'terminal_bench_2_1', short: 'Terminal', suffix: '35%' },
  { id: 'tau3_banking', short: 'τ³ Agent', suffix: '20%' },
  { id: 'deep_swe_opencode', short: 'OpenCode', suffix: '消融' },
]

function compactNumber(value: number) {
  return new Intl.NumberFormat('zh-CN', { notation: 'compact', maximumFractionDigits: 1 }).format(value)
}

function duration(value: number) {
  if (!value) return '—'
  const hours = Math.floor(value / 3600)
  const minutes = Math.round((value % 3600) / 60)
  return hours ? `${hours}h ${minutes}m` : `${minutes}m`
}

function ScoreCell({ row, id }: { row: LeaderboardRow; id: string }) {
  const score = row.benchmarks[id]
  if (!score || score.score === null) {
    return <span className={`cell-status ${score?.status ?? 'pending'}`}>{score?.status === 'running' ? '运行中' : '—'}</span>
  }
  return (
    <div className="score-cell">
      <span>{score.score.toFixed(1)}</span>
      <small>{score.solved}/{score.total}</small>
    </div>
  )
}

export function LeaderboardTable({ data }: { data: Leaderboard }) {
  if (!data.run || data.rows.length === 0) {
    return (
      <div className="empty-leaderboard">
        <div className="empty-orbit"><ShieldCheck size={26} /></div>
        <h3>还没有可计分的结果</h3>
        <p>先配置四个模型，然后运行“先导校准”。计划预览不会调用 API，也不会进入排行榜。</p>
      </div>
    )
  }

  return (
    <div className="table-scroll">
      <table className="leaderboard-table">
        <thead>
          <tr>
            <th className="rank-col">#</th>
            <th className="model-col">模型</th>
            <th className="index-col">Agent Coding Index</th>
            {benchmarkColumns.map((column) => (
              <th key={column.id}>
                {column.short}
                <small>{column.suffix}</small>
              </th>
            ))}
            <th>API 成本<small>估算</small></th>
            <th>执行时间<small>累计</small></th>
            <th>Tokens<small>输入 / 输出</small></th>
          </tr>
        </thead>
        <tbody>
          {data.rows.map((row, index) => (
            <tr key={row.provider_id}>
              <td className="rank-col">
                <span className={`rank-badge rank-${row.rank}`}>{row.rank}</span>
                <span className="rank-delta">
                  {index === 0 ? <ArrowUp size={12} /> : index === data.rows.length - 1 ? <ArrowDown size={12} /> : <Minus size={12} />}
                </span>
              </td>
              <td className="model-col">
                <div className={`model-monogram model-${row.slot}`}>{row.model.slice(0, 1)}</div>
                <div>
                  <strong>{row.model}</strong>
                  <span>{row.model_id}</span>
                </div>
              </td>
              <td className="index-col">
                <div className="index-score">
                  <strong>{row.index_score === null ? '—' : row.index_score.toFixed(1)}</strong>
                  {row.provisional && <span className="provisional">临时</span>}
                </div>
                <div className="coverage-track" title={`评测覆盖 ${row.coverage}%`}>
                  <span style={{ width: `${row.coverage}%` }} />
                </div>
              </td>
              {benchmarkColumns.map((column) => <td key={column.id}><ScoreCell row={row} id={column.id} /></td>)}
              <td className="mono">${row.cost_usd.toFixed(2)}</td>
              <td className="mono">{duration(row.duration_seconds)}</td>
              <td className="token-cell">
                <span>{compactNumber(row.input_tokens)}</span>
                <small>{compactNumber(row.output_tokens)}</small>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

