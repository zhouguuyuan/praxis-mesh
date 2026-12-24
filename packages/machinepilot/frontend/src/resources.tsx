import { useEffect, useState } from 'react'
import { FolderPlus, Play, Search, Pause, Save, FileSearch } from 'lucide-react'
import { api, Json, pretty, resourceUrl } from './api'
import { Empty, ErrorLine, JsonEditor, JsonView, Modal, Status } from './ui'

export const names: Record<string, string> = { 'smart-clean': '智能清理', 'smart-git': '仓库维护', 'smart-backup': '数据备份', 'smart-health': '主机健康', 'smart-service': '服务守护', 'smart-organizer': '文件整理', 'smart-dependency': '依赖更新', 'smart-workspace': '工作空间' }
export const permissionNames: Record<string, string> = { read_content: '读取文件正文', write: '修改授权路径', trash: '可恢复隔离', archive: '版本化归档', permanent_delete: '永久删除', ai: '调用 AI', network: '网络访问', backup: '写入备份仓库', restore: '恢复或撤销', service_restart: '启动 / 停止 / 重启指定服务', dependency_update: '更新依赖声明与锁文件', git_commit: 'Git 提交', git_merge: 'Git 合并', git_push: 'Git Push', deploy: '部署' }
const initial = { id: '', name: '', plugin: 'smart-health', path: null, enabled: false, policy: {}, permissions: { read_paths: [], write_paths: [] }, schedule: { owner: 'manual', trigger: 'manual', interval_seconds: 3600, timeout_seconds: 600, timezone: 'local', coalesce: true, debounce_seconds: 3 }, runtimes: {} }

export function ResourceWizard({ plugins, onClose, onSaved, defaults }: { plugins: Json[], onClose: () => void, onSaved: () => void, defaults?: Json }) {
  const [step, setStep] = useState(0)
  const [draft, setDraft] = useState<Json>(() => ({ ...structuredClone(initial), ...structuredClone(defaults ?? {}) }))
  const [policy, setPolicy] = useState('{}')
  const [paths, setPaths] = useState('{"read_paths": [], "write_paths": []}')
  const [runtimes, setRuntimes] = useState<Json>({ runtimes: {} })
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [schemaReady, setSchemaReady] = useState(false)
  const plugin = plugins.find(p => p.id === draft.plugin)
  useEffect(() => { api('/runtimes').then(setRuntimes).catch(e => setError(e.message)) }, [])
  useEffect(() => {
    let ignore = false
    setSchemaReady(false)
    setError('')
    api('/plugins/' + draft.plugin + '/schema').then(schema => {
      if (ignore) return
      const defaults = Object.fromEntries(Object.entries(schema.properties ?? {}).filter(([, v]) => (v as Json).default !== undefined).map(([k, v]) => [k, (v as Json).default]))
      setPolicy(pretty(defaults)); setSchemaReady(true)
    }).catch(e => { if (!ignore) setError(e.message) })
    return () => { ignore = true }
  }, [draft.plugin])
  function choose(id: string) {
    setSchemaReady(false)
    setPolicy('{}')
    setPaths('{"read_paths": [], "write_paths": []}')
    setDraft(old => ({ ...old, plugin: id, policy: {}, permissions: { read_paths: [], write_paths: [] } }))
  }
  function next() {
    try {
      if (!/^[a-z][a-z0-9_-]{0,63}$/.test(draft.id)) throw new Error('资源标识须以小写字母开头，仅含小写字母、数字、下划线或连字符，最多 64 字符')
      if (!draft.name.trim() || draft.name.length > 160) throw new Error('名称不能为空，且最多 160 字符')
      if (draft.path && !draft.path.startsWith('/')) throw new Error('资源路径须为绝对路径；主机健康可留空')
      const parsedPolicy = JSON.parse(policy), parsedPaths = JSON.parse(paths)
      if (!parsedPolicy || typeof parsedPolicy !== 'object' || Array.isArray(parsedPolicy)) throw new Error('持久策略须为 JSON 对象，不能是数组或 null')
      if (!parsedPaths || typeof parsedPaths !== 'object' || Array.isArray(parsedPaths)) throw new Error('附加授权路径须为 JSON 对象')
      if (Object.entries(parsedPaths).some(([key, value]) => !['read_paths', 'write_paths'].includes(key) || !Array.isArray(value) || value.some(path => typeof path !== 'string'))) throw new Error('附加授权路径仅接受 read_paths / write_paths 字符串数组；操作权限请使用复选框')
      setDraft({ ...draft, policy: parsedPolicy, permissions: { ...draft.permissions, ...parsedPaths } })
      setError(''); setStep(step + 1)
    } catch (e) { setError((e as Error).message) }
  }
  async function save() {
    setBusy(true); setError('')
    try { await api('/resources', { resource: { ...draft, policy: JSON.parse(policy), enabled: false } }); onSaved(); onClose() }
    catch (e) { setError((e as Error).message) } finally { setBusy(false) }
  }
  return <Modal title="添加维护资源" open onClose={onClose} wide>
    <ol className="steps">{['选择插件', '声明策略', '授权与调度', '确认登记'].map((s, i) => <li key={s} aria-current={step === i ? 'step' : undefined} className={step === i ? 'current' : ''}>{i + 1}. {s}</li>)}</ol>
    <ErrorLine error={error} />
    {step === 0 && <div className="form-grid">
      <label className="field">资源标识<input placeholder="例如 downloads" value={draft.id} onChange={e => setDraft({ ...draft, id: e.target.value })} /><small>小写字母开头，仅含字母、数字、下划线或连字符。</small></label>
      <label className="field">名称<input placeholder="例如 下载文件整理" value={draft.name} onChange={e => setDraft({ ...draft, name: e.target.value })} /></label>
      <label className="field">管理插件<select value={draft.plugin} onChange={e => void choose(e.target.value)}>{plugins.filter(p => p.type === 'management-plugin' && !p.removed).map(p => <option value={p.id} key={p.id}>{names[p.id] ?? p.name} ({p.id})</option>)}</select></label>
      <label className="field">资源路径<input placeholder="绝对路径；主机健康可留空" value={draft.path ?? ''} onChange={e => setDraft({ ...draft, path: e.target.value || null })} /></label>
      <div className="notice full">{plugin?.description}{plugin && !plugin.enabled && <p>插件当前未启用。可先登记禁用资源，再到插件页启用插件；不会自动扩大权限。</p>}</div>
    </div>}
    {step === 1 && <><p className="muted">策略由该插件的 JSON Schema 校验。这里只声明目标，不执行操作。保存后可进行真实探测和预览。</p><JsonEditor label="持久策略 JSON" value={policy} onChange={setPolicy} rows={16} />{draft.plugin === 'smart-backup' && <p className="notice">填写 repository 与 password_env 或受限 password_file；数据库默认拒绝不一致复制。备份目标必须位于下步明确授权的既有父目录内。</p>}</>}
    {step === 2 && <><h3>按资源授权</h3><p className="muted">默认不授权写入、网络、AI 或发布。策略不能替代这些许可。密钥只用环境变量引用。</p><div className="permission-grid">{Object.entries(permissionNames).map(([key, label]) => <label className="check" key={key}><input type="checkbox" checked={!!draft.permissions[key]} onChange={e => setDraft({ ...draft, permissions: { ...draft.permissions, [key]: e.target.checked } })} />{label}</label>)}</div>
      <JsonEditor label="附加授权路径 JSON（根路径之外的读取 / 备份目标等）" rows={4} value={paths} onChange={setPaths} />
      <div className="form-grid"><label className="field">调度 owner<select value={draft.schedule.owner} onChange={e => setDraft({ ...draft, schedule: { ...draft.schedule, owner: e.target.value } })}><option value="manual">仅手动</option><option value="daemon">平台 daemon</option><option value="systemd">已有 systemd unit</option></select></label>
        <label className="field">触发方式<select value={draft.schedule.trigger} onChange={e => setDraft({ ...draft, schedule: { ...draft.schedule, trigger: e.target.value } })}>{['manual', 'interval', 'cron', 'file', 'anomaly'].map(x => <option key={x}>{x}</option>)}</select></label>
        {draft.schedule.trigger === 'interval' && <label className="field">间隔（秒）<input type="number" min="5" value={draft.schedule.interval_seconds} onChange={e => setDraft({ ...draft, schedule: { ...draft.schedule, interval_seconds: Number(e.target.value) } })} /></label>}
        {draft.schedule.trigger === 'cron' && <label className="field">Cron（五字段）<input placeholder="0 3 * * *" value={draft.schedule.cron ?? ''} onChange={e => setDraft({ ...draft, schedule: { ...draft.schedule, cron: e.target.value } })} /></label>}
        {draft.schedule.trigger === 'anomaly' && <label className="field">异常来源资源 id<input value={draft.schedule.event_source ?? ''} onChange={e => setDraft({ ...draft, schedule: { ...draft.schedule, event_source: e.target.value } })} /></label>}
        {draft.schedule.owner === 'systemd' && <label className="field">既有 unit<input value={draft.schedule.unit ?? ''} onChange={e => setDraft({ ...draft, schedule: { ...draft.schedule, unit: e.target.value } })} /></label>}
        <label className="field">执行超时（秒）<input type="number" min="1" value={draft.schedule.timeout_seconds} onChange={e => setDraft({ ...draft, schedule: { ...draft.schedule, timeout_seconds: Number(e.target.value) } })} /></label>
      </div><h3>AI 生命周期（可选）</h3><div className="form-grid">{['bootstrap', 'operate', 'reconcile'].map(phase => <label className="field" key={phase}>{phase}<select value={draft.runtimes[phase] ?? ''} onChange={e => { const v = { ...draft.runtimes }; if (e.target.value) v[phase] = e.target.value; else delete v[phase]; setDraft({ ...draft, runtimes: v }) }}><option value="">不使用 AI Runtime</option>{Object.keys(runtimes.runtimes ?? {}).map(id => <option key={id}>{id}</option>)}</select></label>)}</div></>}
    {step === 3 && <><div className="notice">登记后始终为“未启用”。请在资源详情中探测、核对计划，再明确启用。配置包含的权限将持续适用于该资源，不替其他资源授权。</div><JsonView value={{ ...draft, policy: JSON.parse(policy), enabled: false }} /></>}
    <div className="modal-foot"><button onClick={step ? () => setStep(step - 1) : onClose}>{step ? '上一步' : '取消'}</button>{step < 3 ? <button className="primary" onClick={next} disabled={!schemaReady}>下一步</button> : <button className="primary" onClick={() => void save()} disabled={busy}>{busy ? '登记中…' : '登记禁用资源'}</button>}</div>
  </Modal>
}

export function ResourceDetail({ resource, onClose, refresh, notify }: { resource: Json, onClose: () => void, refresh: () => void, notify: (s: string) => void }) {
  const [tab, setTab] = useState('strategy')
  const [plan, setPlan] = useState<Json | null>(null)
  const [output, setOutput] = useState<unknown>(resource.latest ?? null)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [configuration, setConfiguration] = useState(pretty(resource))
  const [action, setAction] = useState('operate')
  const [runId, setRunId] = useState('')
  const [proposalTarget, setProposalTarget] = useState<number | null>(null)
  const [proposalId, setProposalId] = useState('')
  const [proposalPolicy, setProposalPolicy] = useState('{}')
  const native = resource.origin === 'existing-engine'
  async function perform(kind: string) {
    setError(''); setBusy(true)
    try {
      let result: Json
      if (kind === 'save') {
        const value = JSON.parse(configuration)
        for (const key of ['origin', 'editable', 'isolation', 'latest']) delete value[key]
        result = await api(resourceUrl(resource.id, 'save'), { resource: value, revision: resource.revision })
        setPlan(null); notify('配置已保存；旧计划已失效'); refresh(); onClose()
      } else if (kind === 'register-proposal') {
        if (proposalTarget === null || !proposalId) throw new Error('选择提案并填写新资源标识')
        result = await api(resourceUrl(resource.id, 'proposal/' + proposalTarget), { id: proposalId, name: proposalId, policy: JSON.parse(proposalPolicy) })
        notify('提案已登记为禁用资源；没有继承任何写入、AI 或发布授权'); setProposalTarget(null); refresh()
      } else if (kind === 'accept-structure') {
        result = await api(resourceUrl(resource.id, 'accept-structure'), { directories: plan?.snapshot.structure, confirm: true })
        setPlan(null); notify('已批准当前目录结构；请重新预览，尚未执行清理')
      } else if (kind === 'bootstrap' || kind === 'reconcile') {
        result = await api(resourceUrl(resource.id, 'propose'), { phase: kind })
        if (result.agent?.status === 'success') {
          setConfiguration(pretty({ ...resource, policy: result.agent.output.policy, enabled: false }))
          notify('策略提案已载入编辑器；尚未保存或授权，保存后资源保持禁用')
        }
      } else if (kind === 'enabled') {
        result = await api(resourceUrl(resource.id, 'enabled'), { enabled: !resource.enabled, revision: resource.revision })
        if (result.status === 'blocked' || result.status === 'failed') throw new Error(pretty(result))
        notify(resource.enabled ? '资源已暂停' : '资源已启用'); refresh(); onClose()
      } else {
        if (kind === 'run' && (!plan || !['ready', 'unchanged'].includes(plan.status))) throw new Error('先预览并核对当前动作')
        result = await api(resourceUrl(resource.id, kind), kind === 'run' ? { action, preview_id: plan?.preview_id } : { action })
        if (kind === 'plan') { setPlan(result); setRunId('') }
        if (kind === 'run') { setPlan(null); setRunId(result.run_id); notify('任务已入队：' + result.run_id); refresh() }
      }
      setOutput(result); setTab('output')
    } catch (e) {
      if (kind === 'run') setPlan(null)
      setError((e as Error).message)
    } finally { setBusy(false) }
  }
  return <Modal title={resource.name ?? resource.id} open onClose={onClose} wide><div className="detail-summary"><Status value={resource.enabled ? 'enabled' : 'disabled'} /><span>{names[resource.plugin] ?? resource.plugin}</span><span>{native ? '现役引擎 / systemd owner' : '独立资源 worker'}</span></div><p className="path">{resource.path ?? '主机级资源'}</p><ErrorLine error={error} />
    <div className="toolbar"><button disabled={busy} onClick={() => void perform('discover')}><Search size={16} />探测</button><button disabled={busy} onClick={() => void perform('plan')}><FileSearch size={16} />预览</button><button className="primary" disabled={busy || !resource.enabled || !plan || !['ready', 'unchanged'].includes(plan.status)} onClick={() => void perform('run')}><Play size={16} />执行此计划</button>{(!native || resource.id.startsWith('clean:')) && <button disabled={busy} onClick={() => void perform('enabled')}><Pause size={16} />{resource.enabled ? '暂停资源' : '启用资源'}</button>}</div>
    {!native && <div className="toolbar"><button disabled={busy || !resource.permissions.ai || !resource.runtimes.bootstrap} onClick={() => void perform('bootstrap')}>AI 初始策略</button><button disabled={busy || !resource.permissions.ai || !resource.runtimes.reconcile} onClick={() => void perform('reconcile')}>AI 局部复核</button><span className="muted">仅在明确配置 AI 权限与对应阶段 Runtime 后可用；提案不自动保存。</span></div>}
    {resource.plugin === 'smart-clean' && plan?.snapshot?.unknown_directories?.length > 0 && <div className="notice">新目录尚未进入清理范围：{plan?.snapshot.unknown_directories.join('、')}。批准后，这些目录将受已有保留期和清理权限约束。<button disabled={busy} onClick={() => void perform('accept-structure')}>批准此目录结构</button></div>}
    {runId && <p role="status">任务已入队：{runId}</p>}
    {!native && resource.plugin === 'smart-backup' && <label className="field inline">备份操作<select value={action} onChange={e => { setAction(e.target.value); setPlan(null) }}>{['operate', 'init', 'snapshots', 'check', 'restore', 'retain'].map(a => <option key={a}>{a}</option>)}</select></label>}
    <div className="tabs">{[['strategy', '策略与权限'], ['output', '探测 / 计划 / 结果'], ...(!native ? [['edit', '编辑资源']] : [])].map(([id, name]) => <button key={id} aria-pressed={tab === id} onClick={() => setTab(id)}>{name}</button>)}</div>
    {tab === 'strategy' && <><JsonView value={native ? resource.policy : { policy: resource.policy, permissions: resource.permissions, schedule: resource.schedule, runtimes: resource.runtimes }} />{native && <div className="notice">此资源直接读取原策略，不复制第二份授权。领域配置保留原 schema 和门禁。Git 的暂停/恢复在自动化页执行，不隐式改逐仓库发布模式。</div>}</>}
    {tab === 'output' && (output ? <JsonView value={output} /> : <Empty>尚无探测或计划。点击“探测”查看真实资源，点击“预览”检查将要执行的动作。</Empty>)}
    {tab === 'output' && resource.plugin === 'smart-workspace' && (output as Json)?.proposals?.length > 0 && <section><h3>从关联创建待确认资源</h3>{(output as Json).proposals.map((p: Json, i: number) => <div className="notice" key={i}><strong>{names[p.target_plugin]}</strong><p className="path">{p.path}</p><p>{p.reason}</p><button onClick={() => { setProposalTarget(i); setProposalPolicy(p.target_plugin === 'smart-git' ? '{"mode":"review"}' : p.target_plugin === 'smart-backup' ? '{"repository":"请填写明确的备份目标"}' : '{}') }}>配置此提案</button></div>)}{proposalTarget !== null && <><label className="field">新资源标识<input value={proposalId} onChange={e => setProposalId(e.target.value)} /></label><JsonEditor label="接收插件策略 JSON" value={proposalPolicy} onChange={setProposalPolicy} rows={6} /><p className="muted">新资源始终禁用，权限和 Runtime 不会从工作空间继承。虚拟环境提案仅供复核，不证明可删除；接收插件会重新执行自己的保护检查。</p><button disabled={busy} onClick={() => void perform('register-proposal')}>登记禁用提案</button></>}</section>}
    {tab === 'edit' && <><p className="muted">保留 id，按 Schema 编辑。路径或授权变化会使旧计划失效。enabled=true 仍受实际权限校验，建议通过“启用资源”执行预检。</p><JsonEditor label="资源配置 JSON" value={configuration} onChange={setConfiguration} rows={20} /><button disabled={busy} className="primary" onClick={() => void perform('save')}><Save size={16} />保存配置</button></>}
    <div className="modal-foot"><span className="muted">{busy ? '正在调用真实执行器…' : resource.id}</span><button onClick={onClose}>关闭</button></div>
  </Modal>
}

export function ResourceList({ resources, filter, open, add, addReady }: { resources: Json[], filter: string, open: (r: Json) => void, add: () => void, addReady: boolean }) {
  const [query, setQuery] = useState('')
  const [plugin, setPlugin] = useState(filter)
  useEffect(() => setPlugin(filter), [filter])
  const values = resources.filter(r => (!plugin || r.plugin === plugin) && (r.name + r.id + r.path).toLowerCase().includes(query.toLowerCase()))
  return <><div className="toolbar"><label className="search"><Search size={17} /><input aria-label="搜索资源" placeholder="搜索名称、路径或仓库" value={query} onChange={e => setQuery(e.target.value)} /></label><select aria-label="插件筛选" value={plugin} onChange={e => setPlugin(e.target.value)}><option value="">全部插件</option>{Object.entries(names).map(([id, label]) => <option key={id} value={id}>{label}</option>)}</select><button className="primary push" onClick={add} disabled={!addReady} title={!addReady ? '插件列表读取成功后才能添加资源' : undefined}><FolderPlus size={16} />添加资源</button></div>
    {!values.length ? <Empty><h3>没有匹配的维护资源</h3><p>添加资源时先声明策略与权限，默认禁用。现役 Clean/Git 会直接读取原登记表。</p><button onClick={add} disabled={!addReady} title={!addReady ? '插件列表读取成功后才能添加资源' : undefined}>添加资源</button></Empty> : <div className="resource-list">{values.map(r => <button className="resource-row" key={r.id} onClick={() => open(r)}><span className="resource-icon">{r.plugin === 'smart-git' ? 'Git' : '目录'}</span><span className="resource-title"><strong>{r.name ?? r.id}</strong><span className="path">{r.path ?? '主机级资源'}</span></span><span>{names[r.plugin] ?? r.plugin}</span><span className="owner">{r.schedule.owner === 'systemd' ? 'systemd' : r.schedule.owner === 'daemon' ? '平台调度' : '手动'}</span><Status value={r.enabled ? 'enabled' : 'disabled'} /></button>)}</div>}
  </>
}
