import { idempotencyKey } from './api.js';
import { adminVoicesPanel } from './admin-voices.js';
import { providerLimitChanges, providerUsagePanel } from './provider-usage.js';
import { roomGrantsPanel } from './room-grants.js';
import {
  el, button, field, options, heading, panel, table, facts, empty, notice, errorArea, run,
  datetime, businessDay, validityDay, pill, query, showDialog, closeDialog, message,
} from './ui.js';

function submitButton(label, danger = false) {
  return el('button', { type: 'submit', class: `btn ${danger ? 'btn-danger' : 'btn-primary'}` }, label);
}

const agentProviderLabels = { none: '仅使用已审核回复', bailian: '百炼智能体' };
const agentFallbackLabels = { faq: '回退到已审核回复', handoff: '转人工处理' };

function secretDialog(title, account, { detailHref, reset = false } = {}) {
  const password = account.initial_password;
  const identity = facts([['登录账号', account.username], ['商户名称', account.workspace_name]]);
  const detail = detailHref && el('a', { href: detailHref, class: 'btn' }, '查看账号详情');
  const done = button('完成', closeDialog, 'btn-primary');
  if (!password) {
    const confirmation = reset
      ? '服务端已确认密码重置。新密码仅随首次成功响应返回。如需重新签发，请返回账号详情发起新的重置。'
      : '服务端已确认操作完成。初始密码仅随首次成功响应返回。需要新密码时，请在账号详情重置。';
    showDialog(title, el('div', { class: 'stack' }, identity, notice(confirmation),
      el('div', { class: 'actions' }, detail, done)));
    return;
  }
  const feedback = el('span', { class: 'muted small', role: 'status' });
  const secret = el('p', { class: 'secret' }, password);
  showDialog(title, el('div', { class: 'stack' }, identity, notice('初始密码只在本次结果中显示。请通过约定渠道交付给商户。'),
    secret, el('div', { class: 'actions' }, button('复制密码', async () => {
      try { await navigator.clipboard.writeText(secret.textContent); feedback.textContent = '已复制'; }
      catch { feedback.textContent = '请选中密码后手动复制。'; }
    }), detail, done, feedback)));
}

function guardAdminDialog(form, isBusy, routeSignal) {
  const dialog = form.closest('dialog');
  const dismiss = dialog.querySelector('#dialog-close');
  const lifetime = new AbortController();
  const attached = () => !lifetime.signal.aborted && !routeSignal?.aborted && dialog.open && form.isConnected;

  function preventCancel(event) {
    if (attached() && isBusy()) event.preventDefault();
  }

  function dispose() {
    if (!dialog.open || form.isConnected) dismiss.disabled = false;
    dialog.removeEventListener('cancel', preventCancel);
    dialog.removeEventListener('close', closed);
    routeSignal?.removeEventListener('abort', dispose);
    lifetime.abort();
  }

  function closed() {
    if (!attached()) dispose();
  }

  dialog.addEventListener('cancel', preventCancel);
  dialog.addEventListener('close', closed);
  routeSignal?.addEventListener('abort', dispose, { once: true });
  return {
    attached, dispose,
    blockDismiss: (blocked) => { dismiss.disabled = blocked; },
    requestSignal: () => AbortSignal.any([lifetime.signal, AbortSignal.timeout(15_000)]),
  };
}

function adminResultUncertain(failure) {
  return !Number.isInteger(failure.status) || failure.status >= 500 || failure.status === 408;
}

function showCreate(api, { refresh, accountHref, signal }) {
  if (signal.aborted) return;
  const username = el('input', { required: true, minlength: '3', maxlength: '64', autocomplete: 'off', name: 'username' });
  const workspace = el('input', { required: true, maxlength: '100', name: 'workspace_name' });
  const valid = el('input', { type: 'date', required: true, min: businessDay(), name: 'valid_until' });
  const submit = submitButton('创建用户');
  const error = errorArea();
  const form = el('form', { class: 'form' }, field('登录账号', username), field('商户名称', workspace),
    field('服务有效期', valid, '所选日期当天有效，按北京时间计算。'), error, submit);
  let attempt;
  let busy = false;
  let uncertain = false;
  showDialog('创建用户', form);
  const guard = guardAdminDialog(form, () => busy, signal);

  function updateControls() {
    for (const input of [username, workspace, valid]) input.disabled = busy || uncertain;
    submit.disabled = busy;
    guard.blockDismiss(busy);
    submit.textContent = uncertain ? (busy ? '正在确认…' : '确认开户结果') : (busy ? '正在创建…' : '创建用户');
  }

  form.addEventListener('submit', async (event) => {
    event.preventDefault();
    if (busy || !guard.attached()) return;
    const body = uncertain ? attempt.body : {
      username: username.value.trim(), workspace_name: workspace.value.trim(), valid_until: valid.value,
    };
    const fingerprint = JSON.stringify(body);
    if (attempt?.fingerprint !== fingerprint) attempt = { body, fingerprint, key: idempotencyKey() };
    busy = true;
    error.hidden = true;
    updateControls();
    const requestSignal = guard.requestSignal();
    try {
      const { data } = await api('/admin/users', { method: 'POST', body, signal: requestSignal,
        headers: { 'Idempotency-Key': attempt.key } });
      requestSignal.throwIfAborted();
      if (!guard.attached()) return;
      if (!data?.id || !data.username) throw new Error('开户回执缺少账号信息。');
      guard.dispose();
      secretDialog('账号已创建', data, { detailHref: accountHref(data.id) });
      await refresh();
    } catch (errorValue) {
      if (!guard.attached()) return;
      const failure = requestSignal.reason ?? errorValue;
      uncertain = adminResultUncertain(failure);
      error.textContent = uncertain
        ? '暂未确认是否成功开户。可用原资料确认开户结果。若关闭，请先在用户管理中按登录账号查找。'
        : message(failure);
      error.hidden = false;
    } finally {
      busy = false;
      if (guard.attached()) updateControls();
    }
  });
}

const userStatuses = [['', '全部状态'], ['due_soon', '14 天内待续期'], ['active', '有效'], ['expired', '已到期'], ['disabled', '已停用']];

function userListFilters(search) {
  const status = search.get('status');
  return {
    q: (search.get('q') || '').trim().slice(0, 100),
    status: userStatuses.some(([value]) => value === status) ? status : '',
    user_id: search.get('user_id') || '',
  };
}

export function renderUsers(container, api, routeSearch, signal) {
  let variant = userListFilters(routeSearch);
  const accountHref = (id) => `#/admin/users/${encodeURIComponent(id)}${query(variant)}`;
  const search = el('input', { type: 'search', maxlength: '100', placeholder: '登录账号或商户名称', name: 'q', value: variant.q });
  const status = el('select', { name: 'status' }, options(userStatuses, variant.status));
  const submit = submitButton('查询');
  const form = el('form', { class: 'toolbar surface-body' }, field('搜索用户', search), field('资格状态', status), submit);
  const scopeName = el('span', { class: 'muted' });
  const scope = el('div', { class: 'actions surface-body', hidden: true }, scopeName,
    button('清除商户筛选', () => apply(''), 'btn-small'));
  const results = el('div');
  const footer = el('div', { class: 'pager', hidden: true });
  const feedback = errorArea();
  let request;
  let rows = [];
  let moreButton;

  function drawScope(merchant) {
    scope.hidden = !variant.user_id;
    scopeName.textContent = merchant ? `商户范围：${merchant}` : '仅所选商户';
  }

  function apply(userId) {
    variant = { q: search.value.trim(), status: status.value, user_id: userId };
    history.replaceState(null, '', `#/admin/users${query(variant)}`);
    drawScope();
    load();
  }

  async function load(cursor) {
    if (signal.aborted || (cursor && request)) return;
    request?.abort();
    const controller = new AbortController();
    request = controller;
    const current = () => request === controller && !signal.aborted && container.isConnected;
    const startingCount = rows.length;
    const pageButton = moreButton;
    const wasFocused = cursor && document.activeElement === pageButton;
    feedback.hidden = true;
    results.setAttribute('aria-busy', 'true');
    if (cursor && pageButton) {
      pageButton.disabled = true;
      pageButton.textContent = '正在加载…';
    }
    if (!cursor) {
      rows = [];
      moreButton = null;
      footer.replaceChildren();
      footer.hidden = true;
      results.replaceChildren(empty('正在读取用户…'));
    }
    try {
      const { data } = await api(`/admin/users${query({ ...variant, cursor, limit: 25 })}`, { signal: controller.signal });
      if (!current()) return;
      const keepFocus = wasFocused && (document.activeElement === pageButton || document.activeElement === document.body);
      rows = cursor ? [...rows, ...data.items] : data.items;
      moreButton = null;
      footer.replaceChildren();
      footer.hidden = !data.next_cursor;
      if (variant.user_id) drawScope(rows[0]?.workspace_name || rows[0]?.username);
      if (!rows.length) { results.replaceChildren(empty('没有符合条件的用户。')); return; }
      results.replaceChildren(table(['登录账号', '商户', '有效期', '状态', '最近活动', '操作'], rows.map((user) => [
        user.username, user.workspace_name, validityDay(user.valid_until) || '—', pill(user.status), datetime(user.last_activity_at),
        el('a', { href: accountHref(user.id) }, '查看详情'),
      ])));
      if (data.next_cursor) {
        moreButton = button('加载更多', () => load(data.next_cursor), 'btn-small');
        footer.append(moreButton);
      }
      if (keepFocus) results.querySelectorAll('tbody a')[startingCount]?.focus();
    } catch (error) {
      if (!current() || error.name === 'AbortError') return;
      feedback.textContent = message(error);
      feedback.hidden = false;
      if (!cursor) {
        results.replaceChildren();
        footer.replaceChildren(button('重试', () => load(), 'btn-small'));
        footer.hidden = false;
      }
    } finally {
      if (current()) {
        request = null;
        results.removeAttribute('aria-busy');
        if (moreButton) {
          moreButton.disabled = false;
          moreButton.textContent = '加载更多';
        }
      }
    }
  }

  form.addEventListener('submit', (event) => { event.preventDefault(); apply(variant.user_id); });
  signal.addEventListener('abort', () => request?.abort(), { once: true });
  drawScope();
  container.replaceChildren(heading('用户管理', '开通商户并管理账号资格。',
    button('创建用户', () => showCreate(api, { refresh: load, accountHref, signal }), 'btn-primary')),
    el('section', { class: 'surface' }, form, scope, results, feedback, footer));
  return load();
}

const auditLabels = {
  create_user: '开户', change_validity: '修改有效期', disable: '停用', reactivate: '恢复',
  'reset-password': '重置密码', reset_password: '重置密码',
  password_changed: '商户修改密码',
  operator_provision_room: '录入房间授权', operator_revoke_room: '撤销房间授权', operator_provision_voice: '录入音色',
  operator_disable_voice: '停用音色', operator_enable_voice: '恢复音色',
  provider_limits_changed: '调整每日服务调用额度',
  merchant_revoke_installation: '停用 Android 设备',
  session_device_transferred: '同场更换 Android 设备',
};
const passwordResetsByAdmin = new WeakMap();

function auditDetail(event) {
  const changes = event.changes || {};
  const previous = changes.previous_device_id;
  const next = changes.device_id;
  const notes = event.action === 'session_device_transferred'
    ? [previous && `原设备 ${previous.slice(-8)}`, next && `新设备 ${next.slice(-8)}`,
      Number.isInteger(changes.generation) && `场次代次 ${changes.generation}`]
    : event.action === 'provider_limits_changed' ? providerLimitChanges(changes)
    : [changes.room_key, changes.installation_label, changes.authorization_ref, changes.voice_label];
  return [...notes, event.reason].filter(Boolean).join(' · ') || null;
}

export async function renderUser(container, api, id, routeSearch, administrator, signal) {
  const path = `/admin/users/${encodeURIComponent(id)}`;
  const returnHref = `#/admin/users${query(userListFilters(routeSearch))}`;
  const result = await api(path);
  let account = result.data;
  let auditRows = [];
  let auditSequence = 0;
  const pendingPasswordResets = passwordResetsByAdmin.get(administrator) ?? new Map();
  passwordResetsByAdmin.set(administrator, pendingPasswordResets);
  const audit = el('div');
  const activity = el('div', { class: 'surface-body' });
  const accountArea = el('div', { class: 'stack' });

  async function loadAudit(cursor) {
    const current = ++auditSequence;
    audit.replaceChildren(empty('正在读取管理记录…'));
    try {
      const { data } = await api(`${path}/audit${query({ cursor, limit: 25 })}`);
      if (current !== auditSequence) return;
      const items = data.items || [];
      auditRows = cursor ? [...auditRows, ...items] : items;
      if (!auditRows.length) { audit.replaceChildren(empty('暂无管理记录。')); return; }
      audit.replaceChildren(table(['时间', '操作', '操作人', '操作详情', '结果'], auditRows.map((event) => [
        datetime(event.created_at || event.occurred_at), auditLabels[event.action] || event.action,
        event.actor, auditDetail(event),
        event.result === 'success' || !event.result ? '已完成' : event.result,
      ])));
      if (data.next_cursor) audit.append(el('div', { class: 'pager' }, button('加载更多', () => loadAudit(data.next_cursor), 'btn-small')));
    } catch (error) {
      if (current === auditSequence && error.name !== 'AbortError') audit.replaceChildren(notice(message(error), 'inline-error'), button('重试', () => loadAudit(cursor)));
    }
  }

  function reloadAccount() {
    const previous = account;
    return Promise.allSettled([api(path).then(({ data }) => {
      if (signal.aborted || account !== previous || data?.id !== previous.id) return;
      account = data;
      drawAccount();
    }), loadAudit()]);
  }

  function acceptAccountChange(data, form) {
    if (signal.aborted || !form.closest('dialog')?.open) return;
    if (data?.id !== account.id) throw new Error('暂时无法核对账号操作结果，请重新加载账号详情。');
    account = data;
    closeDialog();
    drawAccount();
    reloadAccount();
  }

  async function loadActivity() {
    activity.replaceChildren(empty('正在读取助播统计…'));
    try {
      const { data } = await api(`/admin/analytics/summary${query({ user_id: id, range_days: 7 })}`);
      activity.replaceChildren(facts([['助播场次', data.session_count], ['已播答复', data.reply_count]]));
    } catch (error) {
      if (error.name !== 'AbortError') activity.replaceChildren(notice(message(error), 'inline-error'), button('重试', loadActivity));
    }
  }

  function changeExpiry() {
    const input = el('input', { type: 'date', required: true, min: businessDay(), value: validityDay(account.valid_until) });
    const submit = submitButton('保存有效期');
    const error = errorArea();
    const form = el('form', { class: 'form' }, field('服务有效期', input, '所选日期当天有效，按北京时间计算。'), error, submit);
    let qualification = account;
    form.addEventListener('submit', (event) => {
      event.preventDefault();
      run(submit, error, async () => {
        if (!Number.isSafeInteger(qualification.qualification_version) || !qualification.workspace_id) {
          throw new Error('暂时无法核对当前资格版本，请重新加载账号详情。');
        }
        try {
          const { data } = await api(path, { method: 'PATCH', body: { valid_until: input.value,
            expected_qualification_version: qualification.qualification_version, expected_workspace_id: qualification.workspace_id } });
          acceptAccountChange(data, form);
        } catch (failure) {
          const current = failure.details?.current;
          if (failure.code !== 'qualification_version_conflict' || current?.id !== account.id ||
            !Number.isSafeInteger(current.qualification_version)) throw failure;
          if (signal.aborted || !form.closest('dialog')?.open) return;
          if (current.workspace_id !== qualification.workspace_id) {
            reloadAccount();
            throw new Error('商户工作区已变更。请关闭窗口并核对账号详情后再修改有效期。');
          }
          qualification = current;
          if (account.workspace_id === current.workspace_id && account.qualification_version < current.qualification_version) {
            account = current;
            drawAccount();
          }
          throw new Error(`商户资格已更新。当前服务有效期为 ${validityDay(current.valid_until)}。本次填写已保留，请核对后再次保存。`);
        }
      });
    });
    showDialog('修改商户有效期', form);
  }

  function resetPassword() {
    const reason = el('textarea', { required: true, maxlength: '250', rows: '3' });
    let attempt = pendingPasswordResets.get(id);
    let verifying = Boolean(attempt);
    reason.value = attempt?.reason ?? '';
    const submit = submitButton('确认重置密码');
    const error = errorArea();
    const uncertainText = '暂未确认密码是否已重置。本次登录期间，可在此账号详情按原原因确认重置结果。';
    const form = el('form', { class: 'form' }, notice('旧密码和现有会话将失效，新密码只展示一次。'), field('操作原因', reason), error, submit);
    let busy = false;
    showDialog('重置密码', form);
    const guard = guardAdminDialog(form, () => busy, signal);

    function updateControls() {
      reason.disabled = busy || verifying;
      submit.disabled = busy;
      guard.blockDismiss(busy);
      submit.textContent = verifying ? (busy ? '正在确认…' : '确认重置结果') : (busy ? '正在重置…' : '确认重置密码');
    }

    function showFailure(text) {
      error.textContent = text;
      error.hidden = false;
    }

    if (verifying) showFailure(uncertainText);
    updateControls();
    form.addEventListener('submit', async (event) => {
      event.preventDefault();
      if (busy || !guard.attached()) return;
      const text = reason.value.trim();
      if (!attempt && !text) { showFailure('请填写操作原因。'); return; }
      attempt ??= { reason: text, key: idempotencyKey() };
      pendingPasswordResets.set(id, attempt);
      busy = true;
      error.hidden = true;
      updateControls();
      const requestSignal = guard.requestSignal();
      try {
        const { data } = await api(`${path}/reset-password`, { method: 'POST', body: { reason: attempt.reason }, signal: requestSignal,
          headers: { 'Idempotency-Key': attempt.key } });
        requestSignal.throwIfAborted();
        if (!guard.attached()) return;
        if (data?.id !== id || !data.username) throw new Error('重置回执缺少匹配的账号信息。');
        pendingPasswordResets.delete(id);
        guard.dispose();
        secretDialog('密码已重置', data, { reset: true });
        await reloadAccount();
      } catch (errorValue) {
        if (!guard.attached()) return;
        const failure = requestSignal.reason ?? errorValue;
        verifying = adminResultUncertain(failure);
        if (verifying) {
          showFailure(uncertainText);
        } else {
          pendingPasswordResets.delete(id);
          attempt = undefined;
          showFailure(message(failure));
        }
      } finally {
        busy = false;
        if (guard.attached()) updateControls();
      }
    });
  }

  function changeState(action) {
    const actionLabels = { disable: '停用账号', reactivate: '恢复账号' };
    const explanations = { disable: '商户的登录会话和正在运行的助播将失效。', reactivate: '在有效期内，商户可重新登录并确认开启助播。' };
    const label = actionLabels[action];
    const reason = el('textarea', { required: true, maxlength: '250', rows: '3' });
    const submit = submitButton(`确认${label}`, action === 'disable');
    const error = errorArea();
    const form = el('form', { class: 'form' }, notice(explanations[action]), field('操作原因', reason), error, submit);
    let priorReason, key;
    form.addEventListener('submit', (event) => {
      event.preventDefault();
      run(submit, error, async () => {
        const text = reason.value.trim();
        if (!text) throw new Error('请填写操作原因。');
        if (text !== priorReason) { priorReason = text; key = idempotencyKey(); }
        const { data } = await api(`${path}/${action}`, { method: 'POST', body: { reason: text }, headers: { 'Idempotency-Key': key } });
        acceptAccountChange(data, form);
      });
    });
    showDialog(label, form);
  }

  function drawAccount() {
    const isDisabled = account.status === 'disabled';
    accountArea.replaceChildren(heading(account.workspace_name || account.username, '商户账号详情', el('a', { href: returnHref, class: 'btn' }, '返回用户管理')),
      panel('账号资格', '', el('div', { class: 'surface-body stack' }, facts([
        ['登录账号', account.username], ['账号状态', pill(account.status)], ['服务有效期', validityDay(account.valid_until) || '—'], ['最近活动', datetime(account.last_activity_at)],
      ]), el('div', { class: 'actions' }, button('修改有效期', changeExpiry),
        button(isDisabled ? '恢复账号' : '停用账号', () => changeState(isDisabled ? 'reactivate' : 'disable'), isDisabled ? '' : 'btn-danger'),
        button('重置密码', resetPassword),
        el('a', { class: 'btn', href: `#/admin/analytics?${new URLSearchParams({ user_id: id })}` }, '查看数据分析')))));
  }
  drawAccount();
  const grants = roomGrantsPanel(api, path, loadAudit);
  const voices = adminVoicesPanel(api, path, loadAudit);
  const usage = providerUsagePanel(api, { accountPath: path, workspaceId: account.workspace_id, refreshAudit: loadAudit });
  const agentSettings = el('div', { class: 'surface-body stack' }, empty('正在读取智能体配置…'));
  const agentSettingsError = errorArea();
  const refreshAgentSettings = button('刷新智能体配置', loadAgentSettings, 'btn-small');
  const agentSettingsPanel = panel('智能体配置', '只读查看商户当前的模型模式、供应商、应用和失败回退方式。',
    el('div', { class: 'surface-body stack' }, agentSettingsError, agentSettings), refreshAgentSettings);
  async function loadAgentSettings() {
    refreshAgentSettings.disabled = true;
    agentSettingsError.hidden = true;
    agentSettings.replaceChildren(empty('正在读取智能体配置…'));
    try {
      const { data } = await api(`${path}/settings`);
      agentSettings.replaceChildren(facts([
        ['模型模式', data.reply_model_mode === 'assist' ? '辅助' : data.reply_model_mode === 'observe' ? '观察' : '关闭'],
        ['智能体供应商', agentProviderLabels[data.agent_provider] || data.agent_provider || '未配置'],
        ['百炼应用 ID', data.agent_app_id || '未绑定'],
        ['失败回退', agentFallbackLabels[data.agent_fallback_mode] || data.agent_fallback_mode || '未配置'],
        ['默认音色 ID', data.voice_profile_id || '未设置'],
        ['配置版本', data.revision],
        ['最近更新', datetime(data.updated_at)],
      ]));
    } catch (failure) {
      agentSettings.replaceChildren();
      agentSettingsError.textContent = message(failure);
      agentSettingsError.hidden = false;
    } finally {
      refreshAgentSettings.disabled = false;
    }
  }
  container.replaceChildren(accountArea, panel('近 7 天助播', '', activity), grants.element, voices.element, agentSettingsPanel, usage.element,
    panel('管理记录', '账号、设备、房间授权、音色和调用额度的操作审计。', audit));
  await Promise.all([loadActivity(), grants.load(), voices.load(), agentSettingsPanel.isConnected ? loadAgentSettings() : Promise.resolve(), usage.load(), loadAudit()]);
}
