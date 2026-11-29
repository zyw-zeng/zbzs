import { idempotencyKey } from './api.js';
import { sessionSourceLabel } from './diagnostic-sessions.js';
import { audioFocusReason } from './session-status-reason.js';
import { button, el, empty, errorArea, field, message, options, query, table } from './ui.js';

const results = { audible: '听到', partial: '不完整', not_audible: '未听到' };
const serviceTaskStates = {
  queued: '排队中', generating: '合成中', ready: '待下发', dispatched: '已下发', accepted: '已接收',
  playing: '送音中', completed: '已标记完成', stopped: '已停止', failed: '失败', expired: '已过期',
};
const terminalReceiptStates = {
  completed: { label: '已完成送音' },
  stopped: { label: '已停止', reasons: {
    stopped: '设备停止送音', locally_disarmed: 'Android 本机未允许送音', already_started: '已拦截重复送音',
  } },
  failed: { label: '播放失败', reasons: {
    device_busy: '设备正在处理另一项播报', media_or_usb_error: '音频文件或 USB 送音异常',
  } },
  expired: { label: '已过期', reasons: { expired: '超过设备送音期限' } },
};
const timeFormat = new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit',
  hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23',
});
const maxDelay = 2_147_483_647;
const saveDeadlineMs = 15_000;
const attemptsByAccount = new WeakMap();

function time(value) {
  if (typeof value !== 'string') return '—';
  const date = new Date(value);
  return Number.isFinite(+date) ? timeFormat.format(date) : '—';
}

function terminalReceipt(entry) {
  const reported = entry.device_terminal_receipt;
  const state = Object.hasOwn(terminalReceiptStates, reported?.status) ? terminalReceiptStates[reported.status] : null;
  const reportedAt = time(reported?.received_at);
  const hasTerminal = state !== null && reportedAt !== '—';
  const receivedAt = hasTerminal ? reportedAt : time(entry.device_completed_at);
  if (receivedAt === '—') return '暂无设备终态回执';
  const reasons = hasTerminal && state.reasons;
  const code = reported?.error_code;
  const reason = (reasons && Object.hasOwn(reasons, code) && reasons[code])
    || (hasTerminal && reported.status === 'stopped' && audioFocusReason(code));
  return el('div', { class: 'decision-text' },
    el('strong', {}, hasTerminal ? state.label : terminalReceiptStates.completed.label),
    el('div', { class: 'small muted' }, `回执 ${receivedAt}`),
    reason && el('div', { class: 'small muted' }, reason));
}

function showError(node, error) {
  node.textContent = message(error);
  node.hidden = false;
}

function observation(entry, admin) {
  const check = entry.latest_check;
  if (!check) return '暂无登记';
  return el('div', { class: 'decision-text' },
    el('strong', {}, results[check.result] || '结果未知'),
    el('div', { class: 'small muted' }, `实测 ${time(check.observed_at)}`),
    el('div', { class: 'small muted' }, `登记 ${time(check.recorded_at)} · 已登记 ${entry.check_count} 次`),
    check.delay_ms != null && el('div', {}, `实测起播延迟 ${check.delay_ms} 毫秒`),
    !admin && check.device_label && el('div', {}, `观众设备：${check.device_label}`),
    !admin && check.note && el('div', {}, `备注：${check.note}`));
}

export function listenerChecksPanel(api, path, sessionId, { admin, account }) {
  const endpoint = `${path}/listener-checks`;
  const taskInput = el('input', { name: 'task_id', type: 'search', maxlength: 36, autocomplete: 'off' });
  const list = el('div', { class: 'stack' });
  const readError = errorArea();
  const readStatus = el('p', { class: 'muted small', role: 'status', hidden: true });
  const savedStatus = el('p', { class: 'notice', role: 'status', hidden: true });
  const exportStatus = el('p', { class: 'muted small', role: 'status', hidden: true });
  const search = el('form', { class: 'form', onsubmit(event) {
    event.preventDefault();
    load(taskInput.value.trim());
  } }, field('任务编号', taskInput, '留空查看最近 20 条已下发任务。'),
  el('div', { class: 'actions' }, el('button', { type: 'submit', class: 'btn btn-small' }, '查询任务')));

  const result = el('select', { name: 'result', required: true },
    options([['', '选择听音结果', true], ...Object.entries(results)], ''));
  const observedAt = el('input', { name: 'observed_at', type: 'datetime-local', step: 1 });
  const delay = el('input', { name: 'delay_ms', type: 'number', min: 0, max: maxDelay, step: 1 });
  const device = el('input', { name: 'device_label', maxlength: 64 });
  const note = el('textarea', { name: 'note', rows: 3, maxlength: 240 });
  const writeInputs = [result, observedAt, delay, device, note];
  const selectedLabel = el('p', { class: 'muted small decision-text' });
  const writeError = errorArea();
  const draftNotice = el('p', { class: 'notice warning', role: 'status', tabindex: -1, hidden: true },
    '当前任务的听音登记尚未保存。请先保存或取消登记，再选择其他任务。');
  const save = el('button', { type: 'submit', class: 'btn btn-primary' }, '保存听音登记');
  const cancel = button('取消登记', () => closeEditor(), 'btn-small');
  const editor = !admin && el('form', { class: 'form', 'data-listener-form': '', hidden: true, onsubmit: saveEntry },
    el('h4', {}, '登记听音'), selectedLabel, draftNotice, field('听音结果', result),
    field('实测时间（选填，北京时间）', observedAt, '留空使用服务端登记时间。'),
    field('实测起播延迟（选填，毫秒）', delay),
    field('观众设备说明（选填）', device), field('备注（选填）', note),
    writeError, el('div', { class: 'actions' }, save, cancel));
  result.addEventListener('change', () => { delay.disabled = result.value === 'not_audible'; });

  const summary = el('summary', {}, '独立观众听音');
  const element = el('details', { class: 'pipeline-trace', hidden: true }, summary,
    el('div', { class: 'pipeline-trace-body stack' },
      el('p', { class: 'muted small' }, '设备回执记录播报终端上报的结果，观众实测由另一台设备核对。页面显示北京时间，脱敏文件使用 UTC。'),
      search, readStatus, readError, savedStatus, exportStatus, list, editor));
  let selectedTask = null;
  let lookUpTask = '';
  let activeRead;
  let activeWrite;
  let activeExport;
  const writeAttempts = (account && attemptsByAccount.get(account)) || new Map();
  if (account && !admin) attemptsByAccount.set(account, writeAttempts);
  const attemptKey = (taskId) => `${sessionId}/${taskId}`;
  const pendingWrite = () => writeAttempts.get(attemptKey(selectedTask));

  const attached = () => element.isConnected && Boolean(element.closest('dialog')?.open);
  taskInput.addEventListener('input', cancelExport);

  function select(entry) {
    if (activeWrite || selectedTask === entry.task_id) return;
    if (selectedTask && (result.value || observedAt.value || observedAt.validity.badInput || delay.value ||
      delay.validity.badInput || device.value || note.value)) {
      draftNotice.hidden = false;
      draftNotice.focus();
      return;
    }
    cancelExport();
    closeEditor();
    selectedTask = entry.task_id;
    selectedLabel.textContent = `${entry.kind === 'narration' ? '讲解' : '回复'} · ${entry.task_id}`;
    savedStatus.hidden = true;
    editor.hidden = false;
    const attempt = pendingWrite();
    if (attempt) {
      writeInputs.forEach((input, index) => { input.value = attempt.values[index]; });
      showPendingWrite();
    }
    updateWriteControls();
    (attempt ? save : result).focus();
  }

  function closeEditor() {
    selectedTask = null;
    editor.reset();
    editor.hidden = true;
    writeError.hidden = true;
    draftNotice.hidden = true;
    updateWriteControls();
  }

  function showPendingWrite() {
    showError(writeError, new Error('听音登记结果待核对。请按原填写核对上次结果。'));
  }

  function updateWriteControls() {
    const writing = Boolean(activeWrite);
    const verifying = Boolean(pendingWrite());
    for (const input of writeInputs) input.disabled = writing || verifying;
    delay.disabled ||= result.value === 'not_audible';
    save.disabled = cancel.disabled = writing;
    save.textContent = writing ? '正在保存…' : verifying ? '核对上次登记结果' : '保存听音登记';
  }

  function cancelExport() {
    activeExport?.controller.abort();
    if (activeExport) activeExport.control.disabled = false;
    activeExport = null;
    exportStatus.hidden = true;
  }

  function exportButton(taskId) {
    const control = button('导出脱敏证据', () => exportTask(taskId, control), 'btn-small');
    control.setAttribute('aria-label', `导出任务 ${taskId} 的脱敏证据`);
    if (activeExport?.taskId === taskId) {
      control.disabled = true;
      activeExport.control = control;
    }
    return control;
  }

  async function exportTask(taskId, control) {
    if (!attached() || !element.open || !list.contains(control)) return;
    cancelExport();
    const controller = new AbortController();
    const request = { controller, control, taskId };
    activeExport = request;
    const current = () => activeExport === request && attached() && element.open;
    control.disabled = true;
    exportStatus.className = 'muted small';
    exportStatus.textContent = '正在准备脱敏证据…';
    exportStatus.hidden = false;
    try {
      const { data } = await api(`${path}/tasks/${encodeURIComponent(taskId)}/evidence`, { signal: controller.signal });
      if (!current()) return;
      if (data?.schema_version !== 1 || data.scene?.id !== sessionId || data.task?.id !== taskId) {
        exportStatus.className = 'inline-error';
        exportStatus.textContent = '证据与当前任务不一致，请重试。';
        return;
      }
      const file = new Blob([JSON.stringify(data, null, 2)], { type: 'application/json;charset=utf-8' });
      const url = URL.createObjectURL(file);
      try { el('a', { href: url, download: `送音验收-${taskId}.json` }).click(); }
      finally { setTimeout(() => URL.revokeObjectURL(url), 0); }
      exportStatus.textContent = '已发起脱敏证据文件下载。';
    } catch (error) {
      if (current() && error.name !== 'AbortError') {
        exportStatus.className = 'inline-error';
        exportStatus.textContent = [403, 404, 405].includes(error.status)
          ? '当前任务的脱敏证据不可用，请核对任务后重试。' : '导出脱敏证据失败，请重试。';
      }
    } finally {
      if (activeExport === request) {
        activeExport = null;
        request.control.disabled = false;
      }
    }
  }

  async function load(taskId = lookUpTask, { force = false, preserveExport = false } = {}) {
    if (!attached() || !element.open || (!force && activeRead && taskId === lookUpTask)) return;
    activeRead?.abort();
    if (!preserveExport) cancelExport();
    const request = new AbortController();
    activeRead = request;
    if (lookUpTask !== taskId) list.replaceChildren();
    lookUpTask = taskId;
    readError.hidden = true;
    readStatus.hidden = false;
    readStatus.textContent = '正在读取听音记录…';
    const isCurrent = () => attached() && element.open && activeRead === request && !request.signal.aborted;
    try {
      const { data } = await api(`${endpoint}${query({ task_id: taskId })}`, { signal: request.signal });
      if (!isCurrent()) return;
      if (data?.session_id !== sessionId || !Array.isArray(data.items)
        || (taskId && (data.items.length !== 1 || data.items[0]?.task_id !== taskId))) {
        throw new Error('听音记录与本次查询不一致，请重新查询。');
      }
      readStatus.textContent = `${sessionSourceLabel(data.source)} · 查询时间 ${time(data.as_of)}`;
      const headings = ['任务', '任务下发', '设备终态回执', '观众听音登记', '操作'];
      list.replaceChildren(data.items.length ? table(headings, data.items.map((entry) => [
        el('div', { class: 'decision-text' }, entry.kind === 'narration' ? '讲解' : '回复',
          Object.hasOwn(serviceTaskStates, entry.status)
            && el('div', { class: 'muted small' }, `任务状态 · ${serviceTaskStates[entry.status]}`),
          el('div', { class: 'muted small' }, entry.task_id)),
        time(entry.dispatched_at), terminalReceipt(entry), observation(entry, admin),
        el('div', { class: 'actions' }, !admin && button(writeAttempts.has(attemptKey(entry.task_id)) ? '核对上次登记' : '登记听音',
          () => select(entry), 'btn-small'), exportButton(entry.task_id)),
      ])) : empty(taskId ? '未找到该任务。' : '本场暂无已下发的回复或讲解。'));
    } catch (error) {
      if (!isCurrent() || error.name === 'AbortError') return;
      if (taskId && error.status === 404) {
        readStatus.hidden = true;
        list.replaceChildren(empty('本场未找到该已下发任务。'));
        return;
      }
      readStatus.textContent = list.hasChildNodes() ? '下方为上次读取的记录。' : '';
      showError(readError, error);
    } finally {
      if (activeRead === request) activeRead = null;
    }
  }

  async function saveEntry(event) {
    event.preventDefault();
    if (!attached() || activeWrite || !selectedTask) return;
    const identity = attemptKey(selectedTask);
    let attempt = pendingWrite();
    if (!attempt) {
      const payload = { task_id: selectedTask, result: result.value };
      if (observedAt.value) {
        const observedDate = new Date(`${observedAt.value}+08:00`);
        if (!Number.isFinite(+observedDate)) {
          showError(writeError, new Error('请核对实测时间。'));
          return;
        }
        payload.observed_at = observedDate.toISOString();
      }
      if (result.value !== 'not_audible' && delay.value !== '') payload.delay_ms = delay.valueAsNumber;
      if (device.value.trim()) payload.device_label = device.value.trim();
      if (note.value.trim()) payload.note = note.value.trim();
      attempt = { payload, key: idempotencyKey(), values: writeInputs.map((input) => input.value) };
      writeAttempts.set(identity, attempt);
    }
    const forgetAttempt = () => { if (writeAttempts.get(identity) === attempt) writeAttempts.delete(identity); };
    const request = new AbortController();
    const signal = AbortSignal.any([request.signal, AbortSignal.timeout(saveDeadlineMs)]);
    activeWrite = request;
    writeError.hidden = true;
    updateWriteControls();
    try {
      const { data } = await api(endpoint, { method: 'POST', body: attempt.payload, signal, headers: { 'Idempotency-Key': attempt.key } });
      if (!data?.id || data.task_id !== attempt.payload.task_id) throw new Error('无法核对听音登记回包。');
      forgetAttempt();
      if (!attached()) return;
      closeEditor();
      savedStatus.textContent = '已登记听音结果。';
      savedStatus.hidden = false;
      load(lookUpTask, { force: true });
    } catch (error) {
      const failure = signal.reason ?? error;
      const rejected = failure.status >= 400 && failure.status < 500 && failure.status !== 408;
      if (rejected) forgetAttempt();
      if (attached() && failure.name !== 'AbortError') {
        if (rejected) showError(writeError, failure);
        else showPendingWrite();
      }
    } finally {
      activeWrite = null;
      updateWriteControls();
    }
  }

  element.addEventListener('toggle', () => {
    if (element.open) load();
    else {
      activeRead?.abort();
      activeRead = null;
      cancelExport();
    }
  });

  return { element, refreshIfOpen() {
    return load(lookUpTask, { force: true, preserveExport: true });
  }, openTask(taskId) {
    taskInput.value = lookUpTask = taskId;
    element.open = true;
    summary.focus();
  }, mount() {
    const dialog = element.closest('dialog');
    const content = dialog.querySelector('#dialog-content');
    const observer = new MutationObserver(disposeIfDetached);
    observer.observe(content, { childList: true });
    dialog.addEventListener('close', disposeIfDetached);
    function disposeIfDetached() {
      if (attached()) return;
      activeRead?.abort();
      activeWrite?.abort();
      cancelExport();
      observer.disconnect();
      dialog.removeEventListener('close', disposeIfDetached);
    }
  } };
}
