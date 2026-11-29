import { idempotencyKey } from './api.js';
import { el, button, panel, facts, table, pill, field, empty, notice, errorArea, run, datetime, query, showDialog, message } from './ui.js';

const counts = new Intl.NumberFormat('zh-CN');
const refreshInterval = 60_000;
const readDeadlineMs = 15_000;

export function deviceStatusPanel(api, { signal, manage = false }) {
  const snapshot = el('div', { class: 'stack' }, empty('正在读取设备状态…'));
  const isAttached = () => snapshot.isConnected && !signal.aborted;
  const error = errorArea();
  const refresh = button('刷新设备', load, 'btn-small');
  let hasSnapshot = false;
  let refreshTimer;
  let activeRead;
  let readController;
  signal.addEventListener('abort', () => window.clearTimeout(refreshTimer), { once: true });

  function load() {
    if (!isAttached()) return;
    if (!activeRead) {
      readController = new AbortController();
      activeRead = readSnapshot(readController.signal).finally(() => {
        activeRead = readController = null;
      });
    }
    return activeRead;
  }

  async function readSnapshot(readSignal) {
    window.clearTimeout(refreshTimer);
    refresh.textContent = '读取设备中…';
    snapshot.setAttribute('aria-busy', 'true');
    await run(refresh, error, async () => {
      const requestSignal = AbortSignal.any([signal, readSignal, AbortSignal.timeout(readDeadlineMs)]);
      const { data } = await api('/reports/device-status', { signal: requestSignal }).catch((failure) => {
        if (failure.name === 'TimeoutError') throw new Error('读取设备状态超时，请重试。');
        throw failure;
      });
      if (!isAttached() || requestSignal.aborted) return;
      snapshot.replaceChildren(facts([
        ['工作区在线设备', counts.format(data.online_devices)],
        ['USB 路由就绪', counts.format(data.usb_ready_devices)],
        ['最近在线上报', datetime(data.latest_online_at)],
        ['快照时间', datetime(data.as_of)],
      ]));
      if (!data.online_devices) snapshot.append(empty('当前没有在线 Android 设备。'));
      snapshot.append(el('p', { class: 'muted small' }, 'USB 路由状态来自 Android 上报。观众侧听音需要独立核对。'));
      hasSnapshot = true;
    });
    if (!isAttached()) return;
    if (!error.hidden) {
      if (hasSnapshot) error.append(' 下方显示上次成功的快照。');
      else snapshot.replaceChildren(empty('暂时无法读取当前设备状态。'));
    }
    refresh.textContent = error.hidden ? '刷新设备' : '重试读取设备';
    snapshot.removeAttribute('aria-busy');
    refreshTimer = window.setTimeout(load, refreshInterval);
  }

  const actions = manage ? el('div', { class: 'actions' }, refresh, button('管理设备', () => {
    showDeviceManager(api, async () => {
      if (!isAttached()) return;
      hasSnapshot = false;
      snapshot.replaceChildren(empty('设备已停用，正在重新核对设备状态…'));
      readController?.abort();
      await activeRead;
      await load();
    });
  }, 'btn-small')) : refresh;
  return {
    load,
    element: panel('Android 设备状态', '显示当前工作区的快照，不随报表时间或直播间筛选变化。',
      el('div', { class: 'surface-body stack' }, error, snapshot), actions),
  };
}

const deviceStates = { online: ['active', '在线'], offline: ['expired', '离线'], revoked: ['disabled', '已停用'] };

function showDeviceManager(api, refreshSnapshot) {
  const refresh = button('刷新列表', () => readPage(), 'btn-small');
  const timestamp = el('span', { class: 'muted small' });
  const listing = el('div');
  const listStatus = el('div', { class: 'stack' });
  const confirmation = el('div', { hidden: true });
  const feedback = notice('');
  feedback.hidden = true;
  const view = el('div', { class: 'stack' }, el('p', { class: 'muted small' }, '这里只显示当前账号登记的 Android 设备。'),
    el('div', { class: 'actions' }, refresh, timestamp), feedback, confirmation, listing, listStatus);
  const isOpen = () => view.closest('dialog')?.open;
  const items = new Map();
  const requestKeys = new Map();
  let nextCursor;
  let loading = false;

  function drawList() {
    const locked = loading || !confirmation.hidden;
    refresh.disabled = locked;
    listing.replaceChildren(items.size ? table(['设备', '状态', 'USB 路由', '登记时间', '停用时间', '操作'],
      Array.from(items.values(), (device) => {
        const label = device.label || 'Android';
        const [state, stateLabel] = deviceStates[device.status] || ['', '未知'];
        const revoke = (device.status === 'online' || device.status === 'offline') &&
          button('停用设备', () => confirmDevice(device), 'btn-small btn-danger');
        if (revoke) {
          revoke.disabled = locked;
          revoke.setAttribute('aria-label', `停用设备 ${label}`);
        }
        const identity = el('div', {}, label, el('div', { class: 'muted small' }, `设备编号 ${device.id.slice(-8)}`));
        return [identity, pill(state, stateLabel), device.status === 'online' ? (device.usb_ready ? '就绪' : '未就绪') : '—',
          datetime(device.created_at), datetime(device.revoked_at), revoke || '—'];
      })) : empty('暂无已登记设备。'));
    if (nextCursor) {
      const more = button('加载更多设备', () => readPage(nextCursor), 'btn-small');
      more.disabled = locked;
      listing.append(el('div', { class: 'pager' }, more));
    }
  }

  async function readPage(cursor) {
    if (loading || !confirmation.hidden || !isOpen()) return;
    loading = true;
    if (items.size) drawList();
    refresh.disabled = true;
    listStatus.replaceChildren(empty('正在读取设备列表…'));
    try {
      const { data } = await api(`/app/installations${query({ cursor, limit: 20 })}`);
      if (!isOpen()) return;
      if (!cursor) items.clear();
      for (const device of data.items) items.set(device.id, device);
      nextCursor = data.next_cursor;
      timestamp.textContent = `列表查询时间 ${datetime(data.as_of)}`;
      listStatus.replaceChildren();
    } catch (failure) {
      if (failure.name !== 'AbortError' && isOpen()) {
        listStatus.replaceChildren(notice(message(failure), 'inline-error'), button('重试读取列表', () => readPage(cursor), 'btn-small'));
      }
    } finally {
      loading = false;
      if (isOpen()) {
        if (timestamp.textContent) drawList();
        else refresh.disabled = false;
      }
    }
  }

  function closeConfirmation() {
    confirmation.hidden = true;
    confirmation.replaceChildren();
    drawList();
    refresh.focus();
  }

  function confirmDevice(device) {
    const label = device.label || 'Android';
    const reason = el('textarea', { required: true, maxlength: '400', rows: '3' });
    const cancel = button('取消停用', closeConfirmation);
    const submit = el('button', { type: 'submit', class: 'btn btn-danger' }, '确认停用');
    const error = errorArea();
    const form = el('form', { class: 'form notice' }, el('strong', {}, `确认停用「${label}」？`),
      el('p', { class: 'small' }, `设备编号 ${device.id.slice(-8)} · 登记时间 ${datetime(device.created_at)}。`),
      el('p', { class: 'small' }, '停用会停止这台设备的当前助播。'),
      field('停用原因', reason), error, el('div', { class: 'actions' }, cancel, submit));
    feedback.hidden = true;
    confirmation.hidden = false;
    confirmation.replaceChildren(form);
    drawList();
    reason.focus();
    form.addEventListener('submit', (event) => {
      event.preventDefault();
      run(submit, error, async () => {
        const body = { reason: reason.value.trim() };
        if (!body.reason) throw new Error('请填写停用原因。');
        const fingerprint = JSON.stringify([device.id, body.reason]);
        if (!requestKeys.has(fingerprint)) requestKeys.set(fingerprint, idempotencyKey());
        reason.disabled = cancel.disabled = true;
        try {
          const { data } = await api(`/app/installations/${encodeURIComponent(device.id)}/revoke`, {
            method: 'POST', body, headers: { 'Idempotency-Key': requestKeys.get(fingerprint) },
          });
          requestKeys.delete(fingerprint);
          if (isOpen()) {
            items.set(data.id, data);
            closeConfirmation();
            feedback.textContent = `已停用「${label}」。`;
            feedback.hidden = false;
          }
          await refreshSnapshot();
        } finally { reason.disabled = cancel.disabled = false; }
      });
    });
  }

  showDialog('管理 Android 设备', view);
  readPage();
}
