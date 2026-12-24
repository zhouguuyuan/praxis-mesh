import { useState } from 'react'
import { CheckCircle2, HeartPulse, Play, ShieldCheck } from 'lucide-react'
import { api, Json } from './api'
import { ErrorLine } from './ui'

export function GettingStarted({ plugins, refresh, addHealth }: { plugins: Json[], refresh: () => void, addHealth: () => void }) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const enabled = plugins.some(p => p.id === 'smart-health' && p.enabled)
  async function enableHealth() {
    setBusy(true); setError('')
    try { await api('/plugins/smart-health/action', { action: 'enable' }); refresh() }
    catch (e) { setError((e as Error).message) } finally { setBusy(false) }
  }
  return <section className="getting-started" aria-labelledby="getting-started-title">
    <div className="getting-started-heading"><HeartPulse size={27} /><div><h2 id="getting-started-title">从一次只读健康检查开始</h2><p>不需要 AI 密钥，不修改文件，也不会自动开启定时任务。</p></div></div>
    <ErrorLine error={error} />
    <ol className="getting-started-steps">
      <li><strong>启用健康插件</strong><p>让平台具备采样能力，不会替你启用资源。</p>{enabled ? <span className="status good"><CheckCircle2 size={16} />健康插件已启用</span> : <button disabled={busy} onClick={() => void enableHealth()}>{busy ? '正在启用…' : '启用健康插件'}</button>}</li>
      <li><strong>登记只读资源</strong><p>向导已填好安全默认值。确认后仍保持禁用。</p><button className="primary" disabled={!enabled || busy} onClick={addHealth}>添加只读健康资源</button></li>
      <li><strong>核对，再明确执行</strong><p>打开资源详情，探测 → 启用资源 → 预览 → 执行此计划。完成后到“活动”查看结果。</p><span className="muted"><Play size={14} />首次检查仅手动运行</span></li>
    </ol>
    <p className="getting-started-boundary"><ShieldCheck size={16} />Linux 需要可用的 bubblewrap（bwrap）隔离。缺依赖或系统拒绝隔离时会显示错误，不会自动放宽安全限制。</p>
  </section>
}
