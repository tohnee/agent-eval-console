import { useState } from 'react'
import { CheckCircle2, KeyRound, LoaderCircle, PlugZap, Save, Trash2 } from 'lucide-react'
import { api } from '../api'
import type { Provider } from '../types'

export function ProviderEditor({
  providers,
  onChanged,
}: {
  providers: Provider[]
  onChanged: () => Promise<void>
}) {
  const [selectedId, setSelectedId] = useState(providers[0]?.id ?? '')
  const provider = providers.find((item) => item.id === selectedId) ?? providers[0]
  const [busy, setBusy] = useState('')
  const [message, setMessage] = useState('')
  const [drafts, setDrafts] = useState<Record<string, Record<string, string | boolean | number>>>(() =>
    Object.fromEntries(providers.map((item) => [item.id, {
      display_name: item.display_name,
      model_id: item.model_id,
      api_base: item.api_base,
      api_protocol: item.api_protocol,
      litellm_prefix: item.litellm_prefix,
      api_key_env: item.api_key_env,
      api_key: '',
      reasoning_effort: item.reasoning_effort,
      input_price_per_million: item.input_price_per_million,
      output_price_per_million: item.output_price_per_million,
      enabled: item.enabled,
    }])),
  )

  if (!provider) return null
  const draft = drafts[provider.id]
  const set = (key: string, value: string | boolean | number) =>
    setDrafts((current) => ({ ...current, [provider.id]: { ...current[provider.id], [key]: value } }))

  const save = async (clearKey = false) => {
    setBusy('save')
    setMessage('')
    try {
      await api.updateProvider(provider.id, { ...draft, clear_key: clearKey, extra_headers: {} })
      set('api_key', '')
      setMessage(clearKey ? '密钥已清除' : '配置已加密保存')
      await onChanged()
    } catch (error) {
      setMessage(error instanceof Error ? error.message : '保存失败')
    } finally {
      setBusy('')
    }
  }

  const test = async () => {
    setBusy('test')
    setMessage('')
    try {
      if (draft.api_key) await save(false)
      const result = await api.testProvider(provider.id)
      setMessage(result.message)
      await onChanged()
    } catch (error) {
      setMessage(error instanceof Error ? error.message : '测试失败')
    } finally {
      setBusy('')
    }
  }

  return (
    <div className="provider-editor">
      <nav className="provider-tabs" aria-label="模型槽位">
        {providers.map((item) => (
          <button key={item.id} className={item.id === provider.id ? 'active' : ''} onClick={() => { setSelectedId(item.id); setMessage('') }}>
            <span className={`mini-dot ${item.last_test_status}`} />
            <span>{item.display_name}</span>
            <small>{item.key_state}</small>
          </button>
        ))}
      </nav>
      <div className="provider-form">
        <div className="notice-row">
          <KeyRound size={17} />
          <span>API key 仅发送给后端，加密后写入本机数据卷；不会进入浏览器缓存、命令行或导出文件。</span>
        </div>
        <div className="form-grid two">
          <label>显示名称<input value={String(draft.display_name)} onChange={(e) => set('display_name', e.target.value)} /></label>
          <label>官方模型 ID<input value={String(draft.model_id)} onChange={(e) => set('model_id', e.target.value)} /></label>
        </div>
        <label>官方 API Base URL<input value={String(draft.api_base)} onChange={(e) => set('api_base', e.target.value)} spellCheck={false} /></label>
        <div className="form-grid three">
          <label>API 协议<select value={String(draft.api_protocol)} onChange={(e) => set('api_protocol', e.target.value)}><option value="responses">Responses API</option><option value="chat_completions">Chat Completions</option></select></label>
          <label>LiteLLM provider 前缀<input value={String(draft.litellm_prefix)} onChange={(e) => set('litellm_prefix', e.target.value)} /></label>
          <label>密钥环境变量<input value={String(draft.api_key_env)} onChange={(e) => set('api_key_env', e.target.value)} /></label>
        </div>
        <div className="form-grid two key-line">
          <label>API key<input type="password" value={String(draft.api_key)} placeholder={provider.has_key ? `已保存：${provider.key_state}` : '粘贴官方 API key'} onChange={(e) => set('api_key', e.target.value)} autoComplete="new-password" /></label>
          <label>推理强度<select value={String(draft.reasoning_effort)} onChange={(e) => set('reasoning_effort', e.target.value)}><option value="max">max</option><option value="xhigh">xhigh</option><option value="high">high</option><option value="medium">medium</option><option value="low">low</option></select></label>
        </div>
        <div className="form-grid two">
          <label>输入价 / 1M tokens<input type="number" min="0" step="0.01" value={Number(draft.input_price_per_million)} onChange={(e) => set('input_price_per_million', Number(e.target.value))} /></label>
          <label>输出价 / 1M tokens<input type="number" min="0" step="0.01" value={Number(draft.output_price_per_million)} onChange={(e) => set('output_price_per_million', Number(e.target.value))} /></label>
        </div>
        <label className="check-line"><input type="checkbox" checked={Boolean(draft.enabled)} onChange={(e) => set('enabled', e.target.checked)} /><span>纳入可选模型列表</span></label>
        {message && <div className={`form-message ${message.includes('失败') || message.includes('HTTP 4') ? 'error' : ''}`}><CheckCircle2 size={15} />{message}</div>}
        <div className="form-actions split">
          <button className="danger-quiet" onClick={() => save(true)} disabled={!!busy || !provider.has_key}><Trash2 size={15} />清除密钥</button>
          <div>
            <button className="secondary-button" onClick={test} disabled={!!busy || (!provider.has_key && !draft.api_key)}>{busy === 'test' ? <LoaderCircle className="spin" size={16} /> : <PlugZap size={16} />}测试连接</button>
            <button className="primary-button" onClick={() => save(false)} disabled={!!busy}>{busy === 'save' ? <LoaderCircle className="spin" size={16} /> : <Save size={16} />}保存配置</button>
          </div>
        </div>
      </div>
    </div>
  )
}

