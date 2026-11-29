import { el, errorArea, facts, field, notice, options, query, showDialog } from './ui.js';

const shanghai = new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit',
  hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23',
});
const cutoffFactors = {
  account: '以账号有效期为准', room: '以房间授权为准', both: '账号与房间授权同时到期',
};
const coverage = {
  covered: '当前授权覆盖计划时长。',
  expires_by_plan_end: '授权将在计划结束前或结束时失效。',
  unavailable: '当前所选模式的授权暂不可用。',
};
const maxMinutes = 2_147_483_647;

export function authorizationTime(value) {
  const time = typeof value === 'string' ? Date.parse(value) : NaN;
  return Number.isFinite(time) ? el('time', { datetime: value }, shanghai.format(time)) : null;
}

export function authorizationLimitLabel(factor) {
  return Object.hasOwn(cutoffFactors, factor) ? cutoffFactors[factor] : null;
}

function timestampMicros(value) {
  const millis = typeof value === 'string' ? Date.parse(value) : NaN;
  if (!Number.isFinite(millis)) return null;
  const fraction = /\.(\d{1,6})(?:Z|[+-]\d{2}:\d{2})$/i.exec(value)?.[1] || '';
  return BigInt(millis) * 1_000n + BigInt(fraction.padEnd(6, '0').slice(3));
}

function checkResult(data, roomId, mode, minutes) {
  const plan = data?.plan;
  const window = data?.authorization_window;
  const factor = authorizationLimitLabel(window?.limiting_factor);
  const starts = timestampMicros(plan?.starts_at);
  const ends = timestampMicros(plan?.ends_at);
  const cutoff = timestampMicros(window?.effective_valid_until);
  if (data?.room_id !== roomId || data.mode !== mode || plan?.minutes !== minutes ||
      !Object.hasOwn(coverage, plan.coverage) || starts === null || ends === null ||
      starts !== timestampMicros(data.as_of) || ends - starts !== BigInt(minutes) * 60_000_000n) {
    throw new Error('Invalid authorization plan result');
  }
  const unavailable = plan.coverage === 'unavailable';
  if (unavailable ? window !== null : cutoff === null || !factor || (plan.coverage === 'covered') !== (ends < cutoff)) {
    throw new Error('Invalid authorization coverage');
  }
  return [
    notice(coverage[plan.coverage], plan.coverage === 'covered' ? 'notice' : 'notice warning'),
    facts([['计划结束（北京时间）', authorizationTime(plan.ends_at)],
      ['授权截止（北京时间）', authorizationTime(window?.effective_valid_until) || '暂无可确认截止时间'],
      ['限制来源', factor || '待核对'], ['检查时间（北京时间）', authorizationTime(data.as_of)]]),
    unavailable && el('p', { class: 'muted small' }, mode === 'attended'
      ? '如仅获准观察，可切换到影子观察重新检查。' : '请刷新房间授权，或联系管理员核对。'),
  ];
}

function readError(error) {
  if (error.status === 403 || ['resource_not_found', 'room_or_device_not_found'].includes(error.code)) {
    return '该直播间当前不可检查，请刷新房间授权。';
  }
  if ([404, 405].includes(error.status)) return '当前服务版本暂未提供授权时长检查，请联系管理员。';
  if (error.status === 422) return '请填写有效的计划时长并重新检查。';
  return '暂时无法检查授权时长，请重试。';
}

export function showAuthorizationPlan(api, room, signal) {
  if (signal.aborted || !room.authorized || !room.id) return;
  const mode = el('select', { name: 'mode' }, options([['shadow', '影子观察'], ['attended', '值守播报']], 'shadow'));
  const duration = el('input', { name: 'planned_minutes', type: 'number', inputmode: 'numeric',
    min: '1', max: String(maxMinutes), step: '1', value: '60', required: true });
  const submit = el('button', { class: 'btn btn-primary', type: 'submit' }, '检查时长');
  const error = errorArea();
  const result = el('div', { class: 'stack', 'aria-live': 'polite' });
  const form = el('form', { class: 'form', onsubmit: check }, el('strong', {}, room.label || room.room_key),
    el('p', { class: 'muted small' }, '计划从本次检查开始计算。开播推迟或授权变化后，请重新检查。'),
    field('计划模式', mode), field('计划时长（分钟）', duration), error, submit, result);
  let request;
  showDialog('检查授权时长', form);
  const dialog = form.closest('dialog');
  const attached = () => dialog.open && form.isConnected && !signal.aborted;
  const observer = new MutationObserver(disposeIfDetached);
  observer.observe(form.parentNode, { childList: true });
  dialog.addEventListener('close', disposeIfDetached);
  signal.addEventListener('abort', disposeIfDetached, { once: true });
  mode.addEventListener('change', reset);
  duration.addEventListener('input', reset);
  duration.addEventListener('change', reset);

  function reset() {
    request?.abort();
    request = null;
    submit.disabled = false;
    error.hidden = true;
    result.replaceChildren();
  }

  function disposeIfDetached() {
    if (attached()) return;
    request?.abort();
    request = null;
    observer.disconnect();
    dialog.removeEventListener('close', disposeIfDetached);
    signal.removeEventListener('abort', disposeIfDetached);
  }

  async function check(event) {
    event.preventDefault();
    if (request || !attached()) return;
    reset();
    const minutes = duration.valueAsNumber;
    if (!Number.isInteger(minutes) || minutes < 1 || minutes > maxMinutes) {
      error.textContent = '请填写大于 0 的整数分钟。';
      error.hidden = false;
      return;
    }
    const selectedMode = mode.value;
    const controller = new AbortController();
    request = controller;
    const current = () => request === controller && attached() && selectedMode === mode.value && minutes === duration.valueAsNumber;
    submit.disabled = true;
    result.replaceChildren(notice('正在检查授权时长…'));
    try {
      const parameters = query({ mode: selectedMode, planned_minutes: minutes });
      const { data } = await api(`/rooms/${encodeURIComponent(room.id)}/authorization-plan${parameters}`, { signal: controller.signal });
      if (current()) result.replaceChildren(...checkResult(data, room.id, selectedMode, minutes).filter(Boolean));
    } catch (failure) {
      if (current() && failure.name !== 'AbortError') {
        result.replaceChildren();
        error.textContent = readError(failure);
        error.hidden = false;
      }
    } finally {
      if (request === controller) {
        request = null;
        submit.disabled = false;
      }
    }
  }
}
