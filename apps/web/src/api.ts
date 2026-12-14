import type { ActivityEvent } from './data';

const WORKBENCH_HEADER = 'X-PraxisMesh-Workbench';
const SESSION_HEADER = 'X-PraxisMesh-Session';
const SESSION_STORAGE_KEY = 'praxismesh-workbench-session';
const LOGIN_FRAGMENT = 'praxismesh-login';
export const AUTHENTICATION_REQUIRED_MESSAGE = 'Use the local launcher praxismesh open to sign in to the workbench automatically; no long-lived Bearer token needs to be entered manually.';
const LOGIN_FAILURE_MESSAGE = 'The local sign-in link has expired or cannot be used; reopen the workbench with praxismesh open.';

let token = '';
let session = '';
let sessionExpiresAt = 0;
let authenticationError = '';

export function setAccessToken(value: string) {
  token = value.trim();
  if (token) authenticationError = '';
}
export function getAuthenticationError() { return authenticationError; }

function restoreBrowserSession() {
  try {
    const stored = JSON.parse(window.sessionStorage.getItem(SESSION_STORAGE_KEY) ?? 'null') as {
      value?: unknown; expiresAt?: unknown;
    } | null;
    if (typeof stored?.value === 'string' && typeof stored.expiresAt === 'number'
        && stored.expiresAt > Date.now()) {
      session = stored.value;
      sessionExpiresAt = stored.expiresAt;
    } else {
      window.sessionStorage.removeItem(SESSION_STORAGE_KEY);
    }
  } catch {
    session = '';
    sessionExpiresAt = 0;
  }
}

function setBrowserSession(value: string, expiresIn: number) {
  session = value;
  sessionExpiresAt = Date.now() + expiresIn * 1000;
  try {
    window.sessionStorage.setItem(SESSION_STORAGE_KEY, JSON.stringify({value, expiresAt: sessionExpiresAt}));
  } catch { /* When Web Storage is disabled, keep the short session in this page’s memory. */ }
}

export function clearBrowserSession() {
  authenticationError = '';
  session = '';
  sessionExpiresAt = 0;
  try { window.sessionStorage.removeItem(SESSION_STORAGE_KEY); } catch { /* No cleanup needed when storage is unavailable. */ }
}

function workbenchHeaders(init?: HeadersInit): Headers {
  const headers = new Headers(init);
  headers.set(WORKBENCH_HEADER, '1');
  const current=activeBrowserSession();
  if(current) headers.set(SESSION_HEADER,current);
  return headers;
}

function clearLoginFragment() {
  window.history.replaceState(window.history.state, document.title,
    `${window.location.pathname}${window.location.search}`);
}

function activeBrowserSession() {
  if (session && sessionExpiresAt <= Date.now()) {
    clearBrowserSession();
    return '';
  }
  return session;
}

export async function initializeAuthentication(): Promise<void> {
  restoreBrowserSession();
  const fragment = window.location.hash;
  const parameters = fragment ? new URLSearchParams(fragment.slice(1)) : null;
  if (!parameters?.has(LOGIN_FRAGMENT)) return;

  clearLoginFragment();
  const ticket = parameters.get(LOGIN_FRAGMENT);
  if (!ticket) {
    authenticationError = LOGIN_FAILURE_MESSAGE;
    return;
  }
  try {
    const response = await fetch('/api/auth/exchange', {
      method: 'POST',
      headers: workbenchHeaders({'Content-Type': 'application/json'}),
      body: JSON.stringify({ticket}),
      credentials: 'same-origin',
    });
    if (!response.ok) throw new Error('login failed');
    const body = await response.json() as {authenticated?: boolean;session?:string;expires_in?:number};
    if (body.authenticated !== true || typeof body.session!=='string' || body.session.length<32
        || typeof body.expires_in!=='number' || !Number.isFinite(body.expires_in) || body.expires_in<=0)
      throw new Error('login failed');
    setBrowserSession(body.session,body.expires_in);
    authenticationError='';
  } catch {
    authenticationError = LOGIN_FAILURE_MESSAGE;
  }
}

export function openTerminal(taskId:string, runId:string, offset=0):WebSocket {
  const url=new URL(`/api/tasks/${encodeURIComponent(taskId)}/runs/${encodeURIComponent(runId)}/terminal`,window.location.href);
  url.protocol=url.protocol==='https:'?'wss:':'ws:';
  const socket=new WebSocket(url);
  socket.addEventListener('open',()=>socket.send(JSON.stringify({type:'auth',token,session:activeBrowserSession(),offset})),{once:true});
  return socket;
}

export async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const headers = workbenchHeaders(init?.headers);
  if (init?.body) headers.set('Content-Type', 'application/json');
  if (token) headers.set('Authorization', `Bearer ${token}`);
  const response = await fetch(`/api${path}`, { ...init, headers, credentials: 'same-origin' });
  if (!response.ok) {
    let detail = `${response.status} ${response.statusText}`;
    try {
      const body = await response.json();
      detail = typeof body.detail === 'string' ? body.detail : JSON.stringify(body);
    } catch { /* A reverse proxy may return a non-JSON error page; keep the actual HTTP status. */ }
    if (response.status === 401 && !token) detail = AUTHENTICATION_REQUIRED_MESSAGE;
    throw new Error(detail);
  }
  return response.json() as Promise<T>;
}

export async function subscribeEvents(
  query: URLSearchParams, signal: AbortSignal, receive: (event: ActivityEvent) => void,
): Promise<void> {
  const headers = workbenchHeaders({Accept: 'text/event-stream'});
  if (token) headers.set('Authorization', `Bearer ${token}`);
  const response = await fetch(`/api/events/stream?${query}`, {headers, signal, credentials: 'same-origin'});
  if (!response.ok || !response.body) throw new Error(`Event stream unavailable: HTTP ${response.status}`);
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
      if (buffer.length > 2_000_000) throw new Error('Event frame too large; disconnected, with history retained on the server');
    }
  } finally { await reader.cancel().catch(() => undefined); }
}
