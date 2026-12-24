export type Json = Record<string, any>
let csrf: Promise<string> | undefined

export async function api<T = Json>(path: string, body?: unknown, method?: string, signal?: AbortSignal): Promise<T> {
  const payload = body === undefined ? undefined : JSON.stringify(body, (_key, value) => {
    if (typeof value === 'number' && !Number.isFinite(value)) throw new Error('JSON 数值必须为有限数字；请检查指数溢出，请求尚未发送')
    return value
  })
  const verb = method ?? (body === undefined ? 'GET' : 'POST')
  const headers: Record<string, string> = { Accept: 'application/json' }
  if (verb !== 'GET') {
    csrf ??= fetch('/api/session', { cache: 'no-store' }).then(async r => {
      if (!r.ok) throw new Error('无法建立本地操作会话')
      const value = await r.json()
      if (typeof value.csrf_token !== 'string' || !value.csrf_token) throw new Error('本地操作会话缺少 CSRF 凭据')
      return value.csrf_token
    }).catch(error => { csrf = undefined; throw error })
    headers['X-Mach-CSRF'] = await csrf
    headers['Content-Type'] = 'application/json'
  }
  const response = await fetch('/api' + path, { method: verb, headers, body: payload, cache: 'no-store', signal })
  // 只让下次明确操作重新取凭据，不自动重放可能已产生副作用的请求。
  if (response.status === 403 && verb !== 'GET') csrf = undefined
  let value: unknown
  try {
    value = await response.json()
  } catch (error) {
    if (!(error instanceof SyntaxError)) throw error
    const message = response.ok
      ? `响应契约错误，HTTP ${response.status}：服务返回了非 JSON 响应，请检查服务日志并核对操作结果`
      : `请求失败，HTTP ${response.status}：服务返回了非 JSON 响应，请检查服务状态并核对操作结果`
    throw new Error(message)
  }
  if (!response.ok) {
    const errorBody = value !== null && typeof value === 'object' ? value as Json : undefined
    const message = errorBody?.error ?? errorBody?.detail ?? '请求失败，HTTP ' + response.status
    throw new Error(message + (typeof errorBody?.details === 'string' && errorBody.details ? '\n' + errorBody.details : ''))
  }
  return value as T
}

export const resourceUrl = (id: string, action: string) => '/resource/' + encodeURIComponent(id) + '/' + action
export const displayTime = (at: number | undefined | null) => at ? new Date(at * 1000).toLocaleString('zh-CN', { hour12: false }) : '尚无记录'
export const bytes = (value: number | undefined) => value === undefined ? '未知' : value >= 1024 ** 3 ? (value / 1024 ** 3).toFixed(1) + ' GiB' : (value / 1024 ** 2).toFixed(1) + ' MiB'
export const pretty = (value: unknown) => JSON.stringify(value, null, 2)
