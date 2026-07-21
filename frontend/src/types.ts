export type Provider = {
  id: string
  slot: string
  display_name: string
  model_id: string
  api_base: string
  api_protocol: 'responses' | 'chat_completions'
  litellm_prefix: string
  api_key_env: string
  reasoning_effort: string
  extra_headers: Record<string, string>
  input_price_per_million: number
  output_price_per_million: number
  enabled: boolean
  key_state: string
  has_key: boolean
  last_test_status: 'untested' | 'ok' | 'failed'
  last_test_message: string
  updated_at: string
}

export type DatasetStatus = {
  status: 'missing' | 'ready' | 'error'
  revision: string
  prepared_at?: string | null
  complete?: boolean
  task_count?: number | null
  bytes_on_disk?: number
}

export type Benchmark = {
  id: string
  name: string
  category: string
  description: string
  source_url: string
  ref: string
  runner: string
  harness: string
  supported_harnesses: string[]
  objective: boolean | string
  weight: number
  full_task_count: number
  license: string
  aa_v1_2?: boolean
  requires_judge?: boolean
  dataset: DatasetStatus
}

export type ProfileComponent = { id: string; tasks: number; repeats: number; seed: number; weight: number; harness: string }
export type Compliance = {
  target: string
  protocol_complete: boolean
  percent: number
  distinct_tasks: number
  task_attempts_per_model: number
  official_result: boolean
  disclaimer: string
}
export type Profile = {
  id: string
  name: string
  description: string
  estimated_attempts_per_model: number
  index_name: string
  protocol: string
  immutable?: boolean
  compliance: Compliance
  benchmarks: ProfileComponent[]
}

export type DownloadJob = {
  id: string
  name: string
  mode: 'selected' | 'full'
  status: string
  current_item: string
  completed_items: number
  total_items: number
  bytes_on_disk: number
  request: { profile_id: string; compliance?: Compliance }
  error_message: string
  created_at: string
  finished_at?: string | null
}

export type Run = {
  id: string
  name: string
  profile_id: string
  status: string
  dry_run: boolean
  counts: Record<string, number>
  created_at: string
  started_at?: string | null
  finished_at?: string | null
}

export type BenchmarkScore = {
  score: number | null
  solved: number
  total: number
  ci_low: number
  ci_high: number
  completed_attempts: number
  planned_attempts: number
  cost_usd: number
  status: string
}

export type LeaderboardRow = {
  rank: number
  provider_id: string
  slot: string
  model: string
  model_id: string
  index_score: number | null
  coverage: number
  provisional: boolean
  cost_usd: number
  duration_seconds: number
  input_tokens: number
  output_tokens: number
  benchmarks: Record<string, BenchmarkScore>
}

export type Leaderboard = {
  run: null | {
    id: string
    name: string
    profile_id: string
    status: string
    dry_run: boolean
    index_name?: string
    protocol?: string
    compliance?: Compliance
    created_at: string
  }
  rows: LeaderboardRow[]
  benchmarks: Array<{ id: string; name: string; weight: number; category: string }>
}
