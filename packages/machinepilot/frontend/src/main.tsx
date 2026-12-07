import React, { useCallback, useEffect, useState } from 'react'
import { createRoot } from 'react-dom/client'
import { Activity, Box, CalendarClock, CircleHelp, Cpu, FolderOpen, LayoutDashboard, RefreshCw, Settings, ShieldCheck, Store } from 'lucide-react'
import { api, Json } from './api'
import { ErrorLine } from './ui'
import { ResourceDetail, ResourceList, ResourceWizard } from './resources'
import { ActivityPage, Automations, Marketplace, Overview, Plugins, Runtimes, SettingsPage } from './pages'
import { GettingStarted } from './onboarding'
import './style.css'

const navigation = [
  { id: 'overview', title: '总览', en: 'Overview', icon: LayoutDashboard, description: '主机与维护任务，一处看清。' },
  { id: 'resources', title: '资源', en: 'Resources', icon: FolderOpen, description: '按资源声明策略、授权和执行边界。' },
  { id: 'automations', title: '自动化', en: 'Automations', icon: CalendarClock, description: '触发有来源，调度有唯一 owner。' },
  { id: 'plugins', title: '插件', en: 'Plugins', icon: Box, description: '八类管理能力，以及你安装的扩展。' },
  { id: 'marketplace', title: '扩展市场', en: 'Marketplace', icon: Store, description: '明确来源、固定版本、按需授权。' },
  { id: 'runtimes', title: '运行时', en: 'Runtimes', icon: Cpu, description: '独立选择 Harness 与模型 provider。' },
  { id: 'activity', title: '活动', en: 'Activity', icon: Activity, description: '真实记录、部分失败与可恢复操作。' },
  { id: 'settings', title: '设置', en: 'Settings', icon: Settings, description: '本地配置、后台状态与数据位置。' },
]
function currentPage() { const id = location.hash.slice(1) || 'overview'; return navigation.some(p => p.id === id) ? id : 'overview' }

function App() {
  const [page, setPage] = useState(currentPage), [data, setData] = useState<Json>({}), [error, setError] = useState(''), [toast, setToast] = useState('')
  const [loading, setLoading] = useState(true), [wizard, setWizard] = useState(false), [detail, setDetail] = useState<Json | null>(null), [filter, setFilter] = useState('')
  const [wizardDefaults, setWizardDefaults] = useState<Json | undefined>()
  const selected = navigation.find(n => n.id === page)!
  const refresh = useCallback(async () => {
    setError('')
    try {
      const [overview, resources, plugins, automations, marketplace, runtimes, activity, settings] = await Promise.all(['/overview', '/resources', '/plugins', '/automations', '/marketplace', '/runtimes', '/activity', '/settings'].map(path => api(path)))
      setData({ overview, resources: resources.resources, plugins: plugins.plugins, automations: automations.automations, marketplace, runtimes, activity: activity.activity, settings })
      document.documentElement.dataset.theme = settings.preferences.theme
    } catch (e) { setError((e as Error).message) } finally { setLoading(false) }
  }, [])
  useEffect(() => { void refresh(); const change = () => setPage(currentPage()); window.addEventListener('hashchange', change); return () => window.removeEventListener('hashchange', change) }, [refresh])
  useEffect(() => {
    const events = new EventSource('/api/events')
    events.addEventListener('activity', (event) => { try { const values = JSON.parse((event as MessageEvent).data); setData(old => ({ ...old, activity: values, ...(old.overview ? { overview: { ...old.overview, activity: values.slice(0, 10) } } : {}) })) } catch { setError('活动流格式错误；点击刷新重新读取') } })
    return () => events.close()
  }, [])
  useEffect(() => { if (!toast) return; const id = setTimeout(() => setToast(''), 6000); return () => clearTimeout(id) }, [toast])
  useEffect(() => {
    if (page !== 'overview') return
    const id = setInterval(() => { api('/overview').then(overview => setData(old => ({ ...old, overview }))).catch(e => setError(e.message)) }, 15000)
    return () => clearInterval(id)
  }, [page])
  const go = (id: string) => { location.hash = id }
  const refreshed = () => { void refresh() }
  const addHealth = () => { setWizardDefaults({ id: 'host', name: '只读主机健康' }); setWizard(true) }
  const addResource = () => { setWizardDefaults(undefined); setWizard(true) }
  return <div className="app-shell"><a className="skip-link" href="#main">跳到主要内容</a><aside className="sidebar"><a className="brand" href="#overview"><span className="brand-symbol"><ShieldCheck size={25} /></span><span>MachinePilot<small>本地维护工作台</small></span></a><nav aria-label="主导航">{navigation.map(n => { const Icon = n.icon; return <a key={n.id} href={'#' + n.id} aria-current={page === n.id ? 'page' : undefined}><Icon size={19} /><span>{n.title}<small>{n.en}</small></span></a> })}</nav><div className="sidebar-foot"><span className="local-dot" />仅本机访问<p>策略持久化，权限按资源。<br />没有授权，不替你执行。</p></div></aside><div className="workspace"><div className="topbar"><span><span className="connection-dot" />本地控制台</span><span>127.0.0.1 <ShieldCheck size={14} /></span></div><main id="main"><header className="page-heading"><div><h1>{selected.title}</h1><p>{selected.description}</p></div><button onClick={refreshed} aria-label="刷新数据"><RefreshCw size={16} />刷新</button></header><ErrorLine error={error} />
    {loading && <div className="loading" role="status">正在读取本机策略与运行事实…</div>}
    {!loading && !data.resources && <div className="empty"><h2>无法读取本地平台</h2><p>确认服务已启动，检查上方具体错误，然后刷新。不会用演示数据替代。</p><button onClick={refreshed}>重新读取</button></div>}
    {data.resources && <>
      {data.resources.length === 0 && ['overview', 'resources'].includes(page) && <GettingStarted plugins={data.plugins} refresh={refreshed} addHealth={addHealth} />}
      {page === 'overview' && <Overview data={data.overview} plugins={data.plugins} resources={data.resources} select={id => { setFilter(id); go('resources') }} activity={() => go('activity')} />}
      {page === 'resources' && <ResourceList resources={data.resources} filter={filter} open={setDetail} add={addResource} />}
      {page === 'automations' && <Automations values={data.automations} refresh={refreshed} open={setDetail} notify={setToast} />}
      {page === 'plugins' && <Plugins plugins={data.plugins} refresh={refreshed} notify={setToast} />}
      {page === 'marketplace' && <Marketplace data={data.marketplace} refresh={refreshed} notify={setToast} />}
      {page === 'runtimes' && <Runtimes data={data.runtimes} refresh={refreshed} notify={setToast} />}
      {page === 'activity' && <ActivityPage values={data.activity} refresh={refreshed} notify={setToast} />}
      {page === 'settings' && <SettingsPage data={data.settings} refresh={refreshed} notify={setToast} />}
    </>}
    </main><footer className="main-footer"><span>MachinePilot / 本地优先</span><span><CircleHelp size={14} />未知状态如实保留；预览不会替代执行验收。</span></footer></div>{wizard && <ResourceWizard plugins={data.plugins ?? []} defaults={wizardDefaults} onClose={() => setWizard(false)} onSaved={() => { setFilter(''); go('resources'); refreshed() }} />}{detail && <ResourceDetail resource={detail} onClose={() => setDetail(null)} refresh={refreshed} notify={setToast} />}{toast && <div className="toast" role="status">{toast}</div>}</div>
}

createRoot(document.getElementById('root')!).render(<React.StrictMode><App /></React.StrictMode>)
