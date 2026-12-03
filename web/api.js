const base = '/api/v1/live';
const storageKey = 'live-assistant.web.refresh';
const refreshDeadlineMs = 5_000;
let tokens = null;
let refreshInFlight = null;
let authGeneration = 0;

class ApiError extends Error {
  constructor(status, error, requestId) {
    super(error?.message || '请求未完成，请稍后重试。');
    this.status = status;
    this.code = error?.code;
    this.details = error?.details;
    this.requestId = requestId;
  }
}

function rememberedToken() {
  try { return sessionStorage.getItem(storageKey); } catch { return null; }
}

function remember(value) {
  try {
    if (value) sessionStorage.setItem(storageKey, value);
    else sessionStorage.removeItem(storageKey);
  } catch {
    // The active tab can still use its current session when storage is unavailable.
  }
}

function saveTokens(data) {
  tokens = { access: data.access_token, refresh: data.refresh_token || tokens?.refresh || rememberedToken() };
  remember(tokens.refresh);
}

function clearTokens() {
  authGeneration += 1;
  tokens = null;
  refreshInFlight = null;
  remember(null);
}

async function request(path, { method = 'GET', body, headers = {}, token, signal } = {}) {
  const requestHeaders = new Headers(headers);
  requestHeaders.set('Accept', 'application/json');
  if (body !== undefined) requestHeaders.set('Content-Type', 'application/json');
  if (token) requestHeaders.set('Authorization', `Bearer ${token}`);
  const response = await fetch(`${base}${path}`, {
    method, headers: requestHeaders, signal, cache: 'no-store',
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const envelope = await response.json().catch(() => null);
  signal?.throwIfAborted();
  const requestId = envelope?.request_id;
  if (!response.ok) throw new ApiError(response.status, envelope?.error, requestId);
  if (!envelope && response.status !== 204) throw new ApiError(502, { message: '服务返回了无效响应。' });
  return { data: envelope?.data, etag: response.headers.get('ETag'), requestId };
}

function refreshSession() {
  const credential = tokens?.refresh || rememberedToken();
  if (!credential) return Promise.reject(new ApiError(401, { message: '请重新登录。' }));
  if (refreshInFlight) return refreshInFlight;
  const generation = authGeneration;
  const pending = request('/auth/refresh', {
    method: 'POST', body: { refresh_token: credential }, signal: AbortSignal.timeout(refreshDeadlineMs),
  }).then(({ data }) => {
    if (generation !== authGeneration) throw new ApiError(401, { message: '会话已结束。' });
    saveTokens(data);
    return data;
  }).catch((error) => {
    if (generation === authGeneration && [401, 403].includes(error.status)) clearTokens();
    throw error;
  }).finally(() => {
    if (refreshInFlight === pending) refreshInFlight = null;
  });
  refreshInFlight = pending;
  return pending;
}

async function waitForRefresh(signal) {
  if (!signal) return refreshSession();
  signal.throwIfAborted();
  let onAbort;
  const aborted = new Promise((_, reject) => {
    onAbort = () => reject(signal.reason);
    signal.addEventListener('abort', onAbort, { once: true });
  });
  try {
    return await Promise.race([refreshSession(), aborted]);
  } finally {
    signal.removeEventListener('abort', onAbort);
  }
}

export async function login(username, password) {
  const { data } = await request('/auth/login', { method: 'POST', body: { username, password, client: 'web' } });
  clearTokens();
  saveTokens(data);
  return data.user;
}

export async function resume() {
  if (!rememberedToken()) return null;
  try {
    const data = await refreshSession();
    return data.user || (await api('/me')).data;
  } catch (error) {
    if ([401, 403].includes(error.status)) return null;
    throw error;
  }
}

export async function logout() {
  // Wait for a competing token rotation before revoking the latest session.
  if (refreshInFlight) await refreshInFlight.catch(() => {});
  try {
    if (tokens?.access || tokens?.refresh) await api('/auth/logout', { method: 'POST' });
  } finally {
    clearTokens();
  }
}

export async function changePassword(currentPassword, newPassword) {
  const generation = authGeneration;
  const { data } = await api('/auth/change-password', {
    method: 'POST', body: { current_password: currentPassword, new_password: newPassword },
  });
  if (generation !== authGeneration) return false;
  if (data?.password_changed !== true) throw new ApiError(502);
  clearTokens();
  return true;
}

export async function api(path, options = {}) {
  const generation = authGeneration;
  const access = tokens?.access;
  try {
    return await request(path, { ...options, token: access });
  } catch (error) {
    if (error.status !== 401 || options.signal?.aborted || generation !== authGeneration) throw error;
    try {
      if (!tokens?.access || tokens.access === access) await waitForRefresh(options.signal);
    } catch (refreshError) {
      if ([401, 403].includes(refreshError.status) && (generation === authGeneration || !tokens)) {
        clearTokens();
        window.dispatchEvent(new Event('live:session-ended'));
      }
      throw refreshError;
    }
    if (generation !== authGeneration) throw error;
    options.signal?.throwIfAborted();
    return request(path, { ...options, token: tokens?.access });
  }
}

async function openSse(path, signal, onEvent, lastEventId = '', onOpen) {
  const requestHeaders = new Headers({ Accept: 'text/event-stream', 'Cache-Control': 'no-cache' });
  if (lastEventId) requestHeaders.set('Last-Event-ID', lastEventId);

  async function connect(access) {
    if (access) requestHeaders.set('Authorization', `Bearer ${access}`);
    const response = await fetch(`${base}${path}`, {
      headers: requestHeaders, signal, cache: 'no-store',
    });
    if (response.ok || response.status === 401) return response;
    const envelope = await response.json().catch(() => null);
    throw new ApiError(response.status, envelope?.error, envelope?.request_id);
  }

  let response = await connect(tokens?.access);
  if (response.status === 401) {
    await waitForRefresh(signal);
    response = await connect(tokens?.access);
  }
  if (!response.ok) {
    const envelope = await response.json().catch(() => null);
    throw new ApiError(response.status, envelope?.error, envelope?.request_id);
  }
  if (!response.body) throw new ApiError(502, { message: '实时更新流不可用。' });
  onOpen?.();

  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = '';
  let eventName = 'message';
  let eventId = '';
  let dataLines = [];
  const dispatch = () => {
    if (!dataLines.length) {
      eventName = 'message';
      eventId = '';
      return;
    }
    const raw = dataLines.join('\n');
    let data = raw;
    try { data = JSON.parse(raw); } catch { /* plain text event payload */ }
    onEvent?.({ id: eventId, event: eventName, data, raw });
    eventName = 'message';
    eventId = '';
    dataLines = [];
  };
  const consumeLine = (line) => {
    if (!line) return dispatch();
    if (line.startsWith(':')) return;
    const separator = line.indexOf(':');
    const field = separator < 0 ? line : line.slice(0, separator);
    const value = separator < 0 ? '' : line.slice(separator + 1).replace(/^ /, '');
    if (field === 'event') eventName = value || 'message';
    else if (field === 'id') eventId = value;
    else if (field === 'data') dataLines.push(value);
  };
  while (true) {
    const { value, done } = await reader.read();
    buffer += decoder.decode(value || new Uint8Array(), { stream: !done });
    const lines = buffer.split(/\r?\n/);
    buffer = lines.pop() || '';
    for (const line of lines) consumeLine(line);
    if (done) {
      if (buffer) consumeLine(buffer);
      dispatch();
      return eventId;
    }
  }
}

export function subscribeSse(path, { signal, onEvent, onStatus, onError, retryMs = 1_500, maxRetryMs = 15_000 } = {}) {
  const controller = new AbortController();
  const abort = () => controller.abort(signal?.reason);
  if (signal?.aborted) abort();
  else signal?.addEventListener('abort', abort, { once: true });
  let stopped = false;
  let delay = retryMs;
  let lastEventId = '';
  const wait = (duration) => new Promise((resolve, reject) => {
    const timer = window.setTimeout(resolve, duration);
    const onAbort = () => {
      window.clearTimeout(timer);
      reject(controller.signal.reason || new DOMException('Aborted', 'AbortError'));
    };
    controller.signal.addEventListener('abort', onAbort, { once: true });
  });
  const run = (async () => {
    while (!controller.signal.aborted && !stopped) {
      try {
        onStatus?.('connecting');
        await openSse(path, controller.signal, (event) => {
          if (event.id) lastEventId = event.id;
          delay = retryMs;
          onEvent?.(event);
        }, lastEventId, () => onStatus?.('open'));
        if (controller.signal.aborted || stopped) break;
        onStatus?.('closed');
      } catch (error) {
        if (controller.signal.aborted || error?.name === 'AbortError') break;
        onError?.(error);
        onStatus?.('error', error);
      }
      if (controller.signal.aborted || stopped) break;
      try { await wait(delay); } catch { break; }
      delay = Math.min(maxRetryMs, Math.max(retryMs, delay * 2));
    }
    onStatus?.('closed');
  })();
  const stop = () => {
    stopped = true;
    controller.abort();
    signal?.removeEventListener('abort', abort);
  };
  stop.done = run;
  return stop;
}

export async function* readCursorPages(api, path, signal) {
  const params = new URLSearchParams({ limit: '100' });
  const seen = new Set();
  while (true) {
    signal.throwIfAborted();
    const { data } = await api(`${path}?${params}`, { signal });
    signal.throwIfAborted();
    const next = data?.next_cursor;
    if (!Array.isArray(data?.items) || (next != null && (typeof next !== 'string' || !next || seen.has(next)))) {
      throw new Error('列表分页结果无效。');
    }
    yield data.items;
    if (!next) return;
    seen.add(next);
    params.set('cursor', next);
  }
}

export function idempotencyKey() {
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  return Array.from(bytes, (byte) => byte.toString(16).padStart(2, '0')).join('');
}
