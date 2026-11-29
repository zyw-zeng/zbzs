import { idempotencyKey } from './api.js';
import { el, button, field, panel, table, empty, notice, errorArea, run, pill, datetime, businessDay, validityDay, query,
  showDialog, closeDialog, message } from './ui.js';

const actions = {
  create: ['录入房间授权', '确认录入', '已录入房间授权。'],
  edit: ['编辑房间授权', '保存授权', '已更新房间授权。'],
  restore: ['恢复房间授权', '确认恢复', '已恢复房间授权。'],
  revoke: ['撤销房间授权', '确认撤销', '已撤销房间授权。'],
};
const stateConflicts = new Set(['room_grant_already_exists', 'room_grant_revoked']);

function state(grant) {
  return grant.status === 'revoked' ? pill('disabled', '已撤销') : pill(grant.status);
}

function editAction(grant) { return grant.status === 'revoked' ? 'restore' : 'edit'; }

function endDay(grant) { return validityDay(grant.valid_until) || '长期有效'; }

function scope(grant) {
  const playback = grant.allow_playback ? '允许播报' : '仅观察';
  return el('div', {}, grant.status === 'active' ? playback : `原许可 · ${playback}`,
    el('div', { class: 'muted small' }, grant.allow_model ? '允许外部模型' : '外部模型关闭'));
}

function checkbox(name, label, checked = false) {
  const input = el('input', { type: 'checkbox', name, checked });
  return [input, el('label', { class: 'grant-check' }, input, label)];
}

export function roomGrantsPanel(api, accountPath, refreshAudit) {
  const path = `${accountPath}/room-grants`;
  const rows = new Map();
  const listing = el('div');
  const feedback = notice('');
  const create = button('录入授权', () => showEditor('create'), 'btn-primary');
  const refresh = button('刷新授权', () => load(), 'btn-small');
  const readError = errorArea();
  const retry = button('重试', () => load(failedCursor), 'btn-small');
  const errorTools = el('div', { class: 'surface-body stack', hidden: true }, readError, retry);
  const feedbackArea = el('div', { class: 'surface-body', hidden: true }, feedback);
  const more = button('加载更多', () => load(nextCursor), 'btn-small');
  const pager = el('div', { class: 'pager', hidden: true }, more);
  let sequence = 0;
  let nextCursor, failedCursor;

  function drawRows() {
    listing.replaceChildren(rows.size ? table(['直播间', '状态', '有效期', '授权配置', '操作'],
      Array.from(rows.values(), (grant) => [
        el('div', {}, grant.room_label || grant.room_key,
          grant.room_label && el('div', { class: 'muted small' }, grant.room_key)),
        el('div', {}, state(grant), grant.revoked_at && el('div', { class: 'muted small' }, `撤销于 ${datetime(grant.revoked_at)}`)),
        endDay(grant), scope(grant), el('div', { class: 'actions' },
          button(grant.status === 'revoked' ? '恢复' : '编辑', () => showEditor(editAction(grant), grant), 'btn-small'),
          grant.status !== 'revoked' && button('撤销', () => showEditor('revoke', grant), 'btn-small btn-danger')),
      ])) : empty('该商户暂无房间授权。'));
    pager.hidden = !nextCursor;
  }

  async function load(cursor) {
    if (!listing.isConnected) return;
    const request = ++sequence;
    refresh.disabled = more.disabled = retry.disabled = true;
    errorTools.hidden = true;
    listing.setAttribute('aria-busy', 'true');
    if (!rows.size) listing.replaceChildren(empty('正在读取房间授权…'));
    try {
      const { data } = await api(`${path}${query({ limit: 30, cursor })}`);
      if (request !== sequence || !listing.isConnected) return;
      if (!cursor) rows.clear();
      for (const grant of data.items) rows.set(grant.id, grant);
      nextCursor = data.next_cursor;
      drawRows();
    } catch (failure) {
      if (request !== sequence || !listing.isConnected || failure.name === 'AbortError') return;
      if (!rows.size) listing.replaceChildren();
      failedCursor = cursor;
      readError.textContent = message(failure);
      readError.hidden = errorTools.hidden = false;
    } finally {
      if (request === sequence) {
        listing.removeAttribute('aria-busy');
        refresh.disabled = more.disabled = retry.disabled = false;
      }
    }
  }

  function showEditor(action, initial, carriedApproval) {
    const [title, submitLabel, saved] = actions[action];
    const isCreate = action === 'create';
    const isRestore = action === 'restore';
    const isRevoke = action === 'revoke';
    let current = initial;
    let editableVersion = initial;
    let blocked = false;
    let createConflict;
    let fingerprint, key;
    const room = el('input', { name: 'room_key', required: true, maxlength: '80', autocomplete: 'off', pattern: String.raw`[A-Za-z0-9_\-][A-Za-z0-9_.\-]{0,79}` });
    const reference = el('input', { name: 'authorization_ref', required: true, maxlength: '120', autocomplete: 'off',
      pattern: String.raw`[A-Za-z0-9][A-Za-z0-9._:\-]{0,119}`, value: carriedApproval?.authorization_ref });
    const valid = el('input', { type: 'date', name: 'valid_until', required: true, min: businessDay(),
      value: carriedApproval?.valid_until ?? (initial?.valid_until ? validityDay(initial.valid_until) : '') });
    const [playback, playbackField] = checkbox('allow_playback', '允许播报', action === 'edit' && initial.allow_playback);
    const [model, modelField] = checkbox('allow_model', '允许外部模型', action === 'edit' && initial.allow_model);
    const downgrade = notice('关闭播报权限会停止该房间正在运行的值守助播。授权仍允许观察。', 'notice warning');
    const submit = el('button', { type: 'submit', class: `btn ${isRevoke ? 'btn-danger' : 'btn-primary'}` }, submitLabel);
    const error = errorArea();
    const currentView = el('div', { class: 'stack' });
    const reloadError = errorArea();
    const reload = button('读取当前版本', () => run(reload, reloadError, reloadVersion), 'btn-small');
    const conflict = el('div', { class: 'notice warning stack', hidden: true },
      el('p', {}, '授权记录已有变化。已保留本次输入，请先核对当前版本。'), reload, reloadError, currentView);
    const form = el('form', { class: 'form' },
      isCreate ? field('直播间标识', room) : el('p', {}, initial.room_label || initial.room_key, initial.room_label && ` · ${initial.room_key}`),
      action === 'edit' && carriedApproval && notice('已带入本次审批引用和有效期。授权权限沿用已有记录，可在此明确调整。'),
      isRevoke && notice('撤销会停止该房间正在运行的助播，并阻止使用此授权开启新场次。', 'notice warning'),
      field('审批引用', reference, '填写非敏感审批单号等可追溯编号。'),
      !isRevoke && field('授权有效期', valid, '所选日期当天有效，按北京时间计算。'),
      !isRevoke && el('fieldset', { class: 'form grant-permissions' }, el('legend', {}, '授权权限'),
        (isCreate || isRestore) && el('p', { class: 'muted small' }, '默认仅观察，外部模型权限关闭。'), playbackField, modelField),
      downgrade, conflict, error, submit);
    const isOpen = () => form.closest('dialog')?.open;
    const updateWarning = () => { downgrade.hidden = action !== 'edit' || current?.status !== 'active' || !current.allow_playback || playback.checked; };
    playback.addEventListener('change', updateWarning);
    updateWarning();
    room.addEventListener('input', () => {
      if (!createConflict || room.value.trim() === createConflict.roomKey) return;
      createConflict = undefined;
      current = null;
      fingerprint = undefined;
      blocked = submit.disabled = false;
      conflict.hidden = error.hidden = reloadError.hidden = true;
      currentView.replaceChildren();
    });

    function draftValues() {
      return { authorization_ref: reference.value.trim(), valid_until: valid.value,
        allow_playback: playback.checked, allow_model: model.checked };
    }

    async function reloadVersion() {
      const expectedCreateConflict = createConflict;
      const roomKey = initial?.room_key || room.value.trim();
      const isCurrent = () => isOpen() && (!isCreate || (createConflict === expectedCreateConflict && room.value.trim() === roomKey));
      let response;
      try {
        response = await api(`${path}${query({ room_key: roomKey, limit: 1 })}`);
      } catch (failure) {
        if (isCurrent()) throw failure;
        return;
      }
      if (!isCurrent()) return;
      current = response.data.items.find((grant) => grant.room_key === roomKey) || null;
      if (action === 'edit' && current && current.status !== 'revoked') {
        if (valid.value === validityDay(editableVersion.valid_until)) valid.value = validityDay(current.valid_until);
        if (playback.checked === editableVersion.allow_playback) playback.checked = current.allow_playback;
        if (model.checked === editableVersion.allow_model) model.checked = current.allow_model;
        editableVersion = current;
      }
      blocked = isCreate ? Boolean(current) : !current?.etag || (isRestore ? current.status !== 'revoked' : current.status === 'revoked');
      submit.disabled = blocked;
      fingerprint = undefined;
      updateWarning();
      currentView.replaceChildren(current ? el('div', { class: 'stack' },
        el('strong', {}, current.room_label || current.room_key),
        el('div', { class: 'actions' }, state(current), `有效期 ${endDay(current)}`), scope(current)) : el('p', {}, '未查到此房间的授权。'),
      isCreate && current ? button(current.status === 'revoked' ? '打开现有授权的恢复表单' : '带入草稿编辑现有授权',
        () => {
          if (!isCurrent() || current?.room_key !== roomKey) return;
          showEditor(editAction(current), current, { authorization_ref: reference.value.trim(), valid_until: valid.value });
        }, 'btn-small')
        : el('p', {}, blocked ? '当前状态已变化。关闭窗口并刷新授权后可查看最新操作。' : '请核对当前记录和本次输入，再确认提交。'));
      error.hidden = true;
    }

    form.addEventListener('submit', async (event) => {
      event.preventDefault();
      if (blocked || submit.disabled || !form.reportValidity()) return;
      const method = isCreate || isRevoke ? 'POST' : 'PATCH';
      const target = isCreate ? path : `${path}/${encodeURIComponent(current.id)}${isRevoke ? '/revoke' : ''}`;
      const body = isRevoke ? { authorization_ref: reference.value.trim() } : { ...draftValues(),
        ...(isCreate ? { room_key: room.value.trim() } : { restore_revoked: isRestore }) };
      const etag = current?.etag;
      if (!isCreate && !etag) {
        blocked = submit.disabled = true;
        conflict.hidden = false;
        return;
      }
      const attempt = JSON.stringify([target, etag, body]);
      if (attempt !== fingerprint) { fingerprint = attempt; key = idempotencyKey(); }
      submit.disabled = reload.disabled = true;
      const inputs = [room, reference, valid, playback, model];
      for (const input of inputs) input.disabled = true;
      error.hidden = true;
      try {
        await api(target, { method, body, headers: { 'Idempotency-Key': key, ...(!isCreate && { 'If-Match': etag }) } });
        if (isOpen()) closeDialog();
        if (listing.isConnected) {
          feedback.textContent = saved;
          feedbackArea.hidden = false;
          await Promise.all([load(), refreshAudit()]);
        }
      } catch (failure) {
        if (!isOpen() || failure.name === 'AbortError') return;
        error.textContent = message(failure);
        error.hidden = false;
        if (failure.code === 'idempotency_conflict') fingerprint = undefined;
        if (failure.status === 412 || (failure.status === 409 && stateConflicts.has(failure.code))) {
          if (isCreate) createConflict = { roomKey: body.room_key };
          blocked = true;
          conflict.hidden = false;
          reloadError.hidden = true;
          currentView.replaceChildren();
          reload.disabled = false;
          reload.focus();
        }
      } finally {
        submit.disabled = blocked;
        reload.disabled = false;
        for (const input of inputs) input.disabled = false;
      }
    });
    showDialog(title, form);
  }

  return { load, element: panel('房间授权', '按批准范围录入、调整或撤销该商户的直播间权限。',
    el('div', {}, feedbackArea, listing, errorTools, pager), el('div', { class: 'actions' }, refresh, create)) };
}
