import type { ActivityEvent } from './data';

let token = '';
export function setAccessToken(value: string) { token = value.trim(); }

export function openTerminal(taskId:string, runId:string, offset=0):WebSocket {
  const url=new URL(`/api/tasks/${encodeURIComponent(taskId)}/runs/${encodeURIComponent(runId)}/terminal`,window.location.href);
  url.protocol=url.protocol==='https:'?'wss:':'ws:';
  const socket=new WebSocket(url);
  socket.addEventListener('open',()=>socket.send(JSON.stringify({type:'auth',token,offset})),{once:true});
  return socket;
}

export async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const headers = new Headers(init?.headers);
  if (init?.body) headers.set('Content-Type', 'application/json');
  if (token) headers.set('Authorization', `Bearer ${token}`);
  const response = await fetch(`/api${path}`, { ...init, headers, credentials: 'omit' });
  if (!response.ok) {
    let detail = `${response.status} ${response.statusText}`;
    try {
      const body = await response.json();
      detail = typeof body.detail === 'string' ? body.detail : JSON.stringify(body);
    } catch { /* 反向代理可能返回非 JSON 错误页，保留实际 HTTP 状态。 */ }
    throw new Error(detail);
  }
  return response.json() as Promise<T>;
}

export async function subscribeEvents(
  query: URLSearchParams, signal: AbortSignal, receive: (event: ActivityEvent) => void,
): Promise<void> {
  const headers: Record<string, string> = {Accept: 'text/event-stream'};
  if (token) headers.Authorization = `Bearer ${token}`;
  const response = await fetch(`/api/events/stream?${query}`, {headers, signal, credentials: 'omit'});
  if (!response.ok || !response.body) throw new Error(`事件流不可用：HTTP ${response.status}`);
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = '';
  try {
    while (!signal.aborted) {
      const {value, done} = await reader.read();
      if (done) return;
      buffer += decoder.decode(value, {stream: true}).replace(/\r\n/g, '\n');
      let split: number;
      while ((split = buffer.indexOf('\n\n')) >= 0) {
        const frame = buffer.slice(0, split);
        buffer = buffer.slice(split + 2);
        const data = frame.split('\n').filter(line => line.startsWith('data:'))
          .map(line => line.slice(5).trimStart()).join('\n');
        if (data) receive(JSON.parse(data) as ActivityEvent);
      }
      if (buffer.length > 2_000_000) throw new Error('事件帧过大；已中断，历史记录仍保存在服务端');
    }
  } finally { await reader.cancel().catch(() => undefined); }
}
