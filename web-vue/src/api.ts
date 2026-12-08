import type { AccountUser, LoginResult, RealtimeEvent } from './types'

const API_PREFIX = '/api/v1/live'
const ACCESS_KEY = 'zbzs.vue.access'
const REFRESH_KEY = 'zbzs.vue.refresh'

let accessToken = sessionStorage.getItem(ACCESS_KEY)
let refreshToken = sessionStorage.getItem(REFRESH_KEY)
let refreshPromise: Promise<void> | null = null

export class ApiError extends Error {
  status: number
  code?: string
  details?: unknown

  constructor(status: number, message: string, code?: string, details?: unknown) {
    super(message)
    this.name = 'ApiError'
    this.status = status
    this.code = code
    this.details = details
  }
}

function saveSession(result: LoginResult): void {
  accessToken = result.access_token
  refreshToken = result.refresh_token
  sessionStorage.setItem(ACCESS_KEY, result.access_token)
  sessionStorage.setItem(REFRESH_KEY, result.refresh_token)
}

function clearSession(): void {
  accessToken = null
  refreshToken = null
  sessionStorage.removeItem(ACCESS_KEY)
  sessionStorage.removeItem(REFRESH_KEY)
}

async function parseEnvelope(response: Response): Promise<{ data?: any; error?: any }> {
  const envelope = await response.json().catch(() => null)
  if (!response.ok) {
    throw new ApiError(response.status, envelope?.error?.message || '请求未完成，请稍后重试。', envelope?.error?.code, envelope?.error?.details)
  }
  return envelope || {}
}

function newIdempotencyKey(): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') return crypto.randomUUID()
  return `${Date.now()}-${Math.random().toString(36).slice(2)}-${Math.random().toString(36).slice(2)}`
}

async function requestEnvelope<T>(path: string, options: RequestInit = {}, retry = true): Promise<{ data: T; headers: Headers }> {
  const headers = new Headers(options.headers)
  headers.set('Accept', 'application/json')
  if (options.body && !headers.has('Content-Type')) headers.set('Content-Type', 'application/json')
  if (accessToken) headers.set('Authorization', `Bearer ${accessToken}`)
  const method = (options.method || 'GET').toUpperCase()
  if (!['GET', 'HEAD', 'OPTIONS'].includes(method) && !headers.has('Idempotency-Key')) {
    headers.set('Idempotency-Key', newIdempotencyKey())
  }
  const response = await fetch(`${API_PREFIX}${path}`, { ...options, headers, cache: 'no-store' })
  if (response.status === 401 && retry && refreshToken) {
    await refreshSession()
    return requestEnvelope<T>(path, { ...options, headers }, false)
  }
  const envelope = await parseEnvelope(response)
  return { data: envelope.data as T, headers: response.headers }
}

export async function request<T>(path: string, options: RequestInit = {}, retry = true): Promise<T> {
  return (await requestEnvelope<T>(path, options, retry)).data
}

export async function requestWithMeta<T>(path: string, options: RequestInit = {}, retry = true): Promise<{ data: T; headers: Headers }> {
  return requestEnvelope<T>(path, options, retry)
}

export async function login(username: string, password: string): Promise<AccountUser> {
  const data = await request<LoginResult>('/auth/login', {
    method: 'POST',
    body: JSON.stringify({ username, password, client: 'web' }),
  }, false)
  saveSession(data)
  return data.user
}

export async function resumeSession(): Promise<AccountUser | null> {
  if (!refreshToken) return null
  try {
    await refreshSession()
    return request<AccountUser>('/me')
  } catch {
    clearSession()
    return null
  }
}

async function refreshSession(): Promise<void> {
  if (!refreshToken) throw new ApiError(401, '请重新登录。')
  if (!refreshPromise) {
    const current = refreshToken
    refreshPromise = fetch(`${API_PREFIX}/auth/refresh`, {
      method: 'POST',
      headers: { Accept: 'application/json', 'Content-Type': 'application/json' },
      body: JSON.stringify({ refresh_token: current }),
      cache: 'no-store',
    }).then(async (response) => {
      const envelope = await parseEnvelope(response)
      saveSession(envelope.data as LoginResult)
    }).catch((error) => {
      clearSession()
      throw error
    }).finally(() => { refreshPromise = null })
  }
  return refreshPromise
}

export async function logout(): Promise<void> {
  try {
    if (accessToken) await request('/auth/logout', { method: 'POST' }, false)
  } finally {
    clearSession()
  }
}

function parseSseBlock(block: string): RealtimeEvent | null {
  const data: string[] = []
  let event = 'message'
  let id: string | undefined
  for (const line of block.split(/\r?\n/)) {
    if (line.startsWith('event:')) event = line.slice(6).trim()
    else if (line.startsWith('id:')) id = line.slice(3).trim()
    else if (line.startsWith('data:')) data.push(line.slice(5).trimStart())
  }
  if (!data.length) return null
  try { return { event, id, data: JSON.parse(data.join('\n')) } } catch { return null }
}

export async function streamEvents(signal: AbortSignal, onEvent: (event: RealtimeEvent) => void): Promise<void> {
  const headers = new Headers({ Accept: 'text/event-stream', 'Cache-Control': 'no-cache' })
  if (accessToken) headers.set('Authorization', `Bearer ${accessToken}`)
  const response = await fetch(`${API_PREFIX}/events`, { headers, signal, cache: 'no-store' })
  if (response.status === 401 && refreshToken && !signal.aborted) {
    await refreshSession()
    return streamEvents(signal, onEvent)
  }
  if (!response.ok) {
    const body = await response.json().catch(() => null)
    throw new ApiError(response.status, body?.error?.message || '实时连接失败。', body?.error?.code)
  }
  if (!response.body) throw new ApiError(502, '浏览器不支持流式响应。')
  const reader = response.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ''
  try {
    while (!signal.aborted) {
      const chunk = await reader.read()
      if (chunk.done) break
      buffer += decoder.decode(chunk.value, { stream: true })
      const blocks = buffer.split(/\r?\n\r?\n/)
      buffer = blocks.pop() || ''
      blocks.map(parseSseBlock).filter(Boolean).forEach((event) => onEvent(event!))
    }
  } finally {
    reader.releaseLock()
  }
}

export function hasSession(): boolean { return Boolean(accessToken || refreshToken) }
