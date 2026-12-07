export type Json = Record<string, any>
let csrf: Promise<string> | undefined

export async function api<T = Json>(path: string, body?: unknown, method?: string): Promise<T> {
  const verb = method ?? (body === undefined ? 'GET' : 'POST')
  const headers: Record<string, string> = { Accept: 'application/json' }
  if (verb !== 'GET') {
    csrf ??= fetch('/api/session', { cache: 'no-store' }).then(async r => {
      if (!r.ok) throw new Error('无法建立本地操作会话')
      return (await r.json()).csrf_token
    })
    headers['X-Mach-CSRF'] = await csrf
    headers['Content-Type'] = 'application/json'
  }
  const response = await fetch('/api' + path, { method: verb, headers, body: body === undefined ? undefined : JSON.stringify(body), cache: 'no-store' })
  const value = await response.json()
  if (!response.ok) throw new Error(value.error ?? value.detail ?? '请求失败，HTTP ' + response.status)
  return value as T
}

export const resourceUrl = (id: string, action: string) => '/resource/' + encodeURIComponent(id) + '/' + action
export const displayTime = (at: number | undefined | null) => at ? new Date(at * 1000).toLocaleString('zh-CN', { hour12: false }) : '尚无记录'
export const bytes = (value: number | undefined) => value === undefined ? '未知' : value >= 1024 ** 3 ? (value / 1024 ** 3).toFixed(1) + ' GiB' : (value / 1024 ** 2).toFixed(1) + ' MiB'
export const pretty = (value: unknown) => JSON.stringify(value, null, 2)
