import type { Benchmark, DownloadJob, Leaderboard, Profile, Provider, Run } from './types'

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(path, {
    ...init,
    headers: { 'Content-Type': 'application/json', ...(init?.headers ?? {}) },
  })
  if (!response.ok) {
    const text = await response.text()
    let message = text
    try {
      const payload = JSON.parse(text) as { detail?: string }
      message = payload.detail ?? text
    } catch {
      // Keep raw response.
    }
    throw new Error(message || `HTTP ${response.status}`)
  }
  return response.json() as Promise<T>
}

export const api = {
  providers: () => request<Provider[]>('/api/providers'),
  updateProvider: (id: string, payload: unknown) =>
    request<Provider>(`/api/providers/${id}`, { method: 'PUT', body: JSON.stringify(payload) }),
  testProvider: (id: string) =>
    request<{ ok: boolean; message: string }>(`/api/providers/${id}/test`, { method: 'POST' }),
  benchmarks: () => request<Benchmark[]>('/api/benchmarks'),
  prepareBenchmark: (id: string) =>
    request<Benchmark['dataset']>(`/api/benchmarks/${id}/prepare`, { method: 'POST' }),
  profiles: () => request<Profile[]>('/api/profiles'),
  downloads: () => request<DownloadJob[]>('/api/downloads'),
  startDownload: (payload: unknown) => request<DownloadJob>('/api/downloads', {
    method: 'POST', body: JSON.stringify(payload),
  }),
  cancelDownload: (id: string) => request<DownloadJob>(`/api/downloads/${id}/cancel`, { method: 'POST' }),
  runs: () => request<Run[]>('/api/runs'),
  run: (id: string) => request<Record<string, unknown>>(`/api/runs/${id}`),
  startRun: (payload: unknown) =>
    request<{ id: string; name: string; status: string }>('/api/runs', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  cancelRun: (id: string) =>
    request<{ id: string; status: string }>(`/api/runs/${id}/cancel`, { method: 'POST' }),
  leaderboard: (runId?: string) =>
    request<Leaderboard>(`/api/leaderboard${runId ? `?run_id=${encodeURIComponent(runId)}` : ''}`),
}
