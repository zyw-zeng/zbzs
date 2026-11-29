import { idempotencyKey } from './api.js';
import { button, closeDialog, datetime, el, empty, errorArea, facts, field, message, notice, panel, run, showDialog } from './ui.js';

const providers = [['minimax', 'MiniMax'], ['deepseek', 'DeepSeek']];
const maxLimit = 2_147_483_647;
const numbers = new Intl.NumberFormat('zh-CN');
const validLimit = (value) => value === null || (Number.isInteger(value) && value >= 0 && value <= maxLimit);
const limitLabel = (value) => value === null ? '不限' : `${numbers.format(value)} 次`;

export function providerLimitChanges({ previous, current }) {
  return providers.flatMap(([key, name]) => {
    const before = previous?.[`${key}_limit`];
    const after = current?.[`${key}_limit`];
    return validLimit(before) && validLimit(after) && before !== after
      ? [`${name} ${limitLabel(before)} → ${limitLabel(after)}`] : [];
  });
}

function readInput(input, name) {
  const text = input.value.trim();
  if (!text) return null;
  const value = Number(text);
  if (!/^\d{1,10}$/.test(text) || !validLimit(value)) throw new Error(`${name} 日上限须为 0 至 2147483647 的整数，或留空。`);
  return value;
}

export function providerUsagePanel(api, { accountPath, workspaceId, refreshAudit } = {}) {
  const admin = Boolean(accountPath);
  const path = admin ? `${accountPath}/provider-usage` : '/provider-usage';
  const body = el('div');
  const error = errorArea();
  const feedback = notice('');
  feedback.hidden = true;
  const refresh = button('刷新用量', load, 'btn-small');
  const edit = admin ? button('编辑额度', openEditor, 'btn-small') : null;
  if (edit) edit.disabled = true;
  const element = panel(admin ? '每日服务调用额度' : '今日服务调用',
    '按工作区统计本系统已放行的外部调用，包含失败和超时。',
    el('div', { class: 'surface-body stack' }, body, error, feedback),
    el('div', { class: 'actions' }, refresh, edit));
  let snapshot;

  function verify(response) {
    const data = response.data;
    if (!data?.workspace_id || (workspaceId && workspaceId !== data.workspace_id) ||
        !/^\d{4}-\d{2}-\d{2}$/.test(data.business_day) ||
        !Number.isFinite(Date.parse(data.as_of)) || !Number.isFinite(Date.parse(data.reset_at)) ||
        !Number.isSafeInteger(data.revision) || data.revision < 0 ||
        providers.some(([key]) => !Number.isSafeInteger(data[key]?.used) || data[key].used < 0 || !validLimit(data[key]?.limit))) {
      throw new Error('服务调用用量返回不完整，请刷新重试。');
    }
    return response;
  }

  function draw(response) {
    snapshot = response;
    const data = response.data;
    body.replaceChildren(facts([
      ['北京时间日期', data.business_day],
      ...providers.map(([key, name]) => {
        const { used, limit } = data[key];
        const state = limit === 0 ? ' · 已停用新调用' : limit !== null && used >= limit ? ' · 额度已用完' : '';
        return [name, `已放行 ${numbers.format(used)} 次 · 日上限 ${limitLabel(limit)}${state}`];
      }),
      ['额度重置', `${datetime(data.reset_at)} · 北京时间`],
      ['快照时间', datetime(data.as_of)],
    ]));
    if (edit) edit.disabled = !response.etag;
  }

  async function load() {
    if (!element.isConnected || refresh.disabled) return;
    refresh.disabled = true;
    if (edit) edit.disabled = true;
    error.hidden = true;
    if (!snapshot) body.replaceChildren(empty('正在读取今日调用量…'));
    try {
      const response = verify(await api(path));
      if (element.isConnected) draw(response);
    } catch (failure) {
      if (!element.isConnected || failure.name === 'AbortError') return;
      if (!snapshot) body.replaceChildren();
      if (edit) edit.disabled = true;
      const detail = [404, 405].includes(failure.status)
        ? '当前服务暂未提供服务调用额度，请联系管理员。' : '暂时无法读取服务调用额度，请刷新重试。';
      error.textContent = snapshot ? `仍显示上次成功的用量快照。${detail}` : detail;
      error.hidden = false;
    } finally {
      refresh.disabled = false;
    }
  }

  function openEditor() {
    if (!snapshot?.etag || !element.isConnected) return;
    let base = snapshot;
    const inputFor = (value) => value === null ? '' : String(value);
    const inputs = providers.map(([key, name]) => [key, name, el('input', {
      name: `${key}_limit`, inputmode: 'numeric', maxlength: 10, value: inputFor(base.data[key].limit),
    })]);
    const current = notice('');
    const issue = errorArea();
    const reloadIssue = errorArea();
    const submit = el('button', { type: 'submit', class: 'btn btn-primary' }, '保存额度');
    const reload = button('读取当前额度', reloadCurrent, 'btn-small');
    const conflict = el('div', { class: 'stack', hidden: true }, reloadIssue, reload);
    const form = el('form', { class: 'form' }, notice('0 表示停止新的外部调用，留空表示不限。已缓存的音频仍可使用。'),
      ...inputs.map(([, name, input]) => field(`${name} 日上限`, input)), current, issue, conflict,
      el('div', { class: 'actions' }, button('取消', closeDialog), submit));
    const active = () => element.isConnected && Boolean(form.closest('dialog')?.open);
    const keys = new Map();

    function reloadCurrent() {
      run(reload, reloadIssue, async () => {
        const fresh = verify(await api(path));
        if (!active()) return;
        if (!fresh.etag) throw new Error('未取得当前额度版本，请重新读取。');
        for (const [key, , input] of inputs) {
          if (input.value.trim() === inputFor(base.data[key].limit)) input.value = inputFor(fresh.data[key].limit);
        }
        base = fresh;
        draw(fresh);
        current.textContent = `已读取当前额度。MiniMax ${limitLabel(fresh.data.minimax.limit)}，DeepSeek ${limitLabel(fresh.data.deepseek.limit)}。请核对输入后保存。`;
        conflict.hidden = issue.hidden = true;
        submit.hidden = false;
      });
    }

    current.hidden = true;
    form.addEventListener('submit', (event) => {
      event.preventDefault();
      if (submit.hidden || !active()) return;
      run(submit, issue, async () => {
        const data = Object.fromEntries(inputs.map(([key, name, input]) => [`${key}_limit`, readInput(input, name)]));
        const fingerprint = JSON.stringify([base.etag, data]);
        if (!keys.has(fingerprint)) keys.set(fingerprint, idempotencyKey());
        try {
          const response = verify(await api(path, {
            method: 'PATCH', body: data,
            headers: { 'If-Match': base.etag, 'Idempotency-Key': keys.get(fingerprint) },
          }));
          if (!active()) return;
          draw(response);
          closeDialog();
          feedback.textContent = '已保存每日调用额度。';
          feedback.hidden = false;
          await Promise.all([load(), refreshAudit()]);
        } catch (failure) {
          if (!active()) return;
          if (failure.code === 'idempotency_conflict') keys.delete(fingerprint);
          if (failure.status === 412 || failure.code === 'provider_limits_version_conflict') {
            conflict.hidden = current.hidden = false;
            submit.hidden = true;
            current.textContent = '额度已在另一端变更。已保留本次输入，请读取当前额度后核对。';
            return;
          }
          throw failure;
        }
      });
    });
    showDialog('编辑每日服务调用额度', form);
  }

  return { element, load };
}
