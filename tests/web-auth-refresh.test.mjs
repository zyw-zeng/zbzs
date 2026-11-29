import assert from 'node:assert/strict';
import { setImmediate } from 'node:timers/promises';
import { test } from 'node:test';
import { api, login } from '../web/api.js';

function response(data, status = 200) {
  return { status, ok: status < 400, headers: new Headers(), json: async () => ({ data }) };
}

test('an aborted caller releases its wait without canceling the shared rotation or replaying a write', { timeout: 2_000 }, async (t) => {
  const renewal = Promise.withResolvers();
  const refreshStarted = Promise.withResolvers();
  const writeCalls = [];
  let refreshCount = 0;
  const storage = new Map();
  t.mock.method(globalThis, 'fetch', async (path, options) => {
    if (path.endsWith('/auth/login')) {
      return response({ access_token: 'old-access', refresh_token: 'old-refresh', user: { role: 'platform_admin' } });
    }
    if (path.endsWith('/auth/refresh')) {
      refreshCount += 1;
      refreshStarted.resolve(options.signal);
      return renewal.promise;
    }
    const rotated = options.headers.get('Authorization') === 'Bearer new-access';
    if (path.endsWith('/admin/users')) {
      assert.equal(options.method, 'POST');
      writeCalls.push(rotated);
      return response(null, 401);
    }
    assert.ok(path.endsWith('/admin/operations'));
    return rotated ? response({ available: true }) : response(null, 401);
  });

  const originalStorage = Object.getOwnPropertyDescriptor(globalThis, 'sessionStorage');
  Object.defineProperty(globalThis, 'sessionStorage', { configurable: true, value: {
    getItem: (key) => storage.get(key) ?? null,
    setItem: (key, value) => storage.set(key, value),
    removeItem: (key) => storage.delete(key),
  } });
  t.after(() => {
    if (originalStorage) Object.defineProperty(globalThis, 'sessionStorage', originalStorage);
    else delete globalThis.sessionStorage;
  });

  await login('local-operator', 'fixture-only');

  const ops = api('/admin/operations');
  const sharedSignal = await refreshStarted.promise;
  const owner = new AbortController();
  const write = api('/admin/users', {
    method: 'POST', signal: owner.signal,
    body: { username: 'new-user', workspace_name: 'Fixture workspace', valid_until: '2099-12-31' },
  });
  const rejected = assert.rejects(write, { name: 'AbortError' });
  await setImmediate();
  assert.deepEqual(writeCalls, [false]);

  owner.abort();
  await rejected;
  assert.equal(sharedSignal.aborted, false);
  renewal.resolve(response({ access_token: 'new-access', refresh_token: 'new-refresh' }));

  assert.deepEqual((await ops).data, { available: true });
  assert.equal(refreshCount, 1);
  assert.deepEqual(writeCalls, [false]);
});
