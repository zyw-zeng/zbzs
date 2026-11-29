import { idempotencyKey } from './api.js';
import { el, options, field, button, panel, facts, empty, notice, errorArea, run, datetime, pill, query, showDialog, message } from './ui.js';

const cadence = (seconds) => seconds === 0 ? '轮间不等待' : `每轮后等待 ${seconds} 秒`;
const hasNewDraft = (script) => script.published_revision !== script.draft_revision;

function windowText(window) {
  if (!window) return '全天';
  return `${window.start} 至${window.end < window.start ? '次日' : ''} ${window.end}`;
}

function versions(script) {
  return el('div', { class: 'version-badges' },
    script.published_revision != null && pill('active', `已发布 v${script.published_revision}`),
    hasNewDraft(script) && pill('', `草稿 v${script.draft_revision}`));
}

function draftChanges(script, draft) {
  const changes = {};
  if (script.label !== draft.label) changes.label = draft.label;
  if (JSON.stringify(script.lines) !== JSON.stringify(draft.lines)) changes.lines = draft.lines;
  if (script.interval_seconds !== draft.interval_seconds) changes.interval_seconds = draft.interval_seconds;
  if (script.playback_window?.start !== draft.playback_window?.start
      || script.playback_window?.end !== draft.playback_window?.end) changes.playback_window = draft.playback_window;
  return changes;
}

export function narrationPanel(api, getRooms, getDefaultRoom, onPublicationChange) {
  const room = el('select', { 'aria-label': '选择讲解直播间' });
  const record = el('div');
  const edit = button('新增讲解脚本', () => openEditor(room.value, script?.id), 'btn-small');
  let script;
  let sequence = 0;

  function updateRooms() {
    const rooms = getRooms().filter((item) => item.authorized);
    const chosen = [room.value, getDefaultRoom(), rooms[0]?.id].find((id) => rooms.some((item) => item.id === id));
    room.replaceChildren(...options(rooms.length ? rooms.map((item) => [item.id, item.label || item.room_key]) : [['', '暂无授权直播间']], chosen ?? ''));
    room.disabled = !rooms.length;
  }

  async function load() {
    const current = ++sequence;
    const roomId = room.value;
    script = undefined;
    edit.hidden = true;
    record.replaceChildren(empty(roomId ? '正在读取讲解脚本…' : '添加授权直播间后可配置讲解。'));
    if (!roomId) return;
    try {
      const { data } = await api(`/narration${query({ room_id: roomId, limit: 1 })}`);
      if (current !== sequence) return;
      script = data.items[0];
      edit.textContent = script ? '查看和编辑' : '新增讲解脚本';
      edit.hidden = false;
      if (!script) { record.replaceChildren(empty('该直播间尚未配置讲解脚本。')); return; }
      record.replaceChildren(el('div', { class: 'surface-body stack' }, versions(script), facts([
        ...(hasNewDraft(script) ? [
          ['草稿内容', `${script.label} · ${script.lines.length} 条短句`], ['草稿节奏', cadence(script.interval_seconds)],
          ['草稿播报时段', windowText(script.playback_window)],
        ] : []),
        ...(script.published_revision != null ? [
          ['发布内容', `${script.published_label} · ${script.published_line_count} 条短句`],
          ['发布节奏', cadence(script.published_interval_seconds)],
          ['发布播报时段', windowText(script.published_playback_window)],
        ] : []),
      ])));
    } catch (error) {
      if (current === sequence && error.name !== 'AbortError') record.replaceChildren(notice(message(error), 'inline-error'), button('重试', load));
    }
  }

  async function openEditor(roomId, id) {
    const roomLabel = getRooms().find((item) => item.id === roomId)?.label || '所选直播间';
    const view = el('div', { class: 'stack' }, empty('正在读取讲解脚本…'));
    showDialog(id ? '编辑讲解脚本' : '新建讲解脚本', view);
    let current, etag;
    try {
      if (id) ({ data: current, etag } = await api(`/narration/${encodeURIComponent(id)}`));
      if (!view.closest('dialog')?.open) return;
    } catch (error) {
      if (view.closest('dialog')?.open) view.replaceChildren(notice(message(error), 'inline-error'), button('重试', () => openEditor(roomId, id)));
      return;
    }

    const name = el('input', { required: true, value: current?.label || '' });
    const lines = el('textarea', { required: true, rows: '6' }, current?.lines.join('\n') || '');
    const interval = el('input', { type: 'number', required: true, min: '0', max: '3600', step: '1', value: current?.interval_seconds ?? 0 });
    const start = el('input', { type: 'time', name: 'playback_start', step: '60', value: current?.playback_window?.start || '' });
    const end = el('input', { type: 'time', name: 'playback_end', step: '60', value: current?.playback_window?.end || '' });
    const playback = el('div', { class: 'stack', role: 'group', 'aria-label': '每日讲解播报时段' },
      el('div', { class: 'toolbar' }, field('每日开始（北京时间）', start), field('每日结束（北京时间）', end)),
      el('p', { class: 'muted small' }, '两项都留空表示全天。结束早于开始时跨到次日。时段限制在 Android 现场开启讲解后生效。'));
    const status = notice('');
    const preview = el('ol', { class: 'narration-line-preview' });
    const review = el('details', { class: 'narration-review' }, el('summary', {}, '预览草稿顺序'), preview);
    const error = errorArea();
    const success = notice('');
    success.hidden = true;
    const save = el('button', { type: 'submit', class: 'btn btn-primary' }, '保存讲解草稿');
    const publish = button('发布已保存的脚本', () => submit(publish, () => setPublication('publish')));
    const withdraw = button('撤回脚本', () => submit(withdraw, () => setPublication('withdraw')), 'btn-danger');
    const verify = button('核对发布状态', () => submit(verify, verifyPublication));
    const form = el('form', { class: 'form' }, el('p', { class: 'muted' }, roomLabel), status,
      field('脚本名称', name), field('讲解短句', lines, '每行一条，按从上到下播放。共 1 至 30 条短句，每条最多 28 字。'),
      review, field('轮间等待（秒）', interval, '0 至 3600 秒。0 表示一轮播完后无需等待。'), playback, success, error,
      el('div', { class: 'actions' }, save, publish, withdraw, verify));
    view.replaceChildren(form);
    let busy = false;
    let pendingPublication;
    const requestKeys = new Map();

    function shortLines() { return lines.value.split('\n').map((line) => line.trim()).filter(Boolean); }

    function drawPreview() {
      const sentences = shortLines();
      preview.replaceChildren(...sentences.map((line) => el('li', {}, line)));
      review.hidden = !sentences.length;
    }

    function drawStatus() {
      const verifying = Boolean(pendingPublication);
      verify.hidden = !verifying;
      verify.disabled = !verifying;
      save.disabled = verifying;
      publish.hidden = !current;
      publish.disabled = verifying || Boolean(current && !hasNewDraft(current));
      withdraw.hidden = current?.published_revision == null;
      withdraw.disabled = verifying;
      if (pendingPublication) {
        const action = pendingPublication.action === 'publish' ? '发布' : '撤回';
        verify.textContent = pendingPublication.receipt ? '重读当前发布状态' : `确认${action}结果`;
        status.replaceChildren(pendingPublication.receipt ? '当前发布状态待核对。' : `上次${action}结果待确认。`);
        return;
      }
      status.replaceChildren(current ? versions(current) : '新脚本 · 草稿尚未保存');
      if (current?.published_revision != null) status.append(el('p', { class: 'small' },
        `${current.published_label} · ${current.published_line_count} 条 · ${cadence(current.published_interval_seconds)} · 发布于 ${datetime(current.published_at)}`),
      el('p', { class: 'small' }, `发布播报时段 ${windowText(current.published_playback_window)}（北京时间）`));
    }

    function readDraft() {
      const playbackWindow = start.value || end.value ? { start: start.value, end: end.value } : null;
      return { label: name.value.trim(), lines: shortLines(), interval_seconds: interval.valueAsNumber, playback_window: playbackWindow };
    }

    function hasPartialTimeInput() { return start.validity.badInput || end.validity.badInput; }

    function draftValues() {
      const draft = readDraft();
      if (hasPartialTimeInput() || (draft.playback_window && (!start.value || !end.value))) {
        throw new Error('请同时填写开始和结束时间，或同时留空。');
      }
      if (draft.playback_window) {
        if (!start.validity.valid || !end.validity.valid) throw new Error('请填写精确到分钟的开始和结束时间。');
        if (start.value === end.value) throw new Error('开始和结束时间不能相同。全天播报请同时留空。');
      }
      return draft;
    }

    function syncUntouchedFields(previous) {
      const edits = draftChanges(previous, readDraft());
      if (!Object.hasOwn(edits, 'label')) name.value = current.label;
      if (!Object.hasOwn(edits, 'lines')) lines.value = current.lines.join('\n');
      if (!Object.hasOwn(edits, 'interval_seconds')) interval.value = current.interval_seconds;
      if (!hasPartialTimeInput() && !Object.hasOwn(edits, 'playback_window')) {
        start.value = current.playback_window?.start || '';
        end.value = current.playback_window?.end || '';
      }
      drawPreview();
    }

    function getKey(fingerprint) {
      if (!requestKeys.has(fingerprint)) requestKeys.set(fingerprint, idempotencyKey());
      return requestKeys.get(fingerprint);
    }

    async function readLatest() {
      const previous = current;
      const response = await api(`/narration/${encodeURIComponent(previous.id)}`);
      if (!view.closest('dialog')?.open) return false;
      if (!response.etag || response.data?.id !== previous.id || response.data.room_id !== roomId) {
        throw new Error('服务返回了无效的讲解脚本状态。');
      }
      ({ data: current, etag } = response);
      syncUntouchedFields(previous);
      return true;
    }

    async function submit(control, perform) {
      if (busy || control.disabled) return;
      busy = true;
      for (const action of [save, publish, withdraw, verify]) if (action !== control) action.disabled = true;
      success.hidden = true;
      try {
        await run(control, error, async () => {
          try { await perform(); }
          catch (failure) {
            if (failure.status !== 412 || !current) throw failure;
            if (!await readLatest()) return;
            onPublicationChange(roomId);
            await load();
            throw new Error(`服务器草稿已更新为 v${current.draft_revision}，名称为「${current.label}」，共 ${current.lines.length} 条短句，${cadence(current.interval_seconds)}，播报时段 ${windowText(current.playback_window)}（北京时间）。本次修改已保留，其余字段已同步。请核对后再操作。`);
          }
        });
      } finally {
        busy = false;
        drawStatus();
        if (view.closest('dialog')?.open && document.activeElement === control && (control.disabled || control.hidden)) {
          (pendingPublication ? verify : save).focus();
        }
      }
    }

    async function accept(response, confirmation) {
      ({ data: current, etag } = response);
      success.textContent = confirmation;
      success.hidden = false;
      await load();
    }

    async function setPublication(action) {
      if (action === 'publish' && Object.keys(draftChanges(current, draftValues())).length) throw new Error('请先保存当前修改，再发布脚本。');
      if (!etag) throw new Error('缺少脚本版本，请重新打开后再操作。');
      pendingPublication = { action, path: `/narration/${encodeURIComponent(current.id)}/${action}`,
        headers: { 'If-Match': etag, 'Idempotency-Key': idempotencyKey() } };
      await verifyPublication();
    }

    async function verifyPublication() {
      const operation = pendingPublication;
      if (!operation) return;
      if (!operation.receipt) {
        try {
          operation.receipt = await api(operation.path, { method: 'POST', headers: operation.headers });
        } catch (failure) {
          if (failure.name === 'AbortError') throw failure;
          if (!failure.status || [408, 429].includes(failure.status) || failure.status >= 500) {
            throw new Error('暂时无法确认上次操作。可按原请求确认结果。');
          }
          pendingPublication = undefined;
          throw failure;
        }
        onPublicationChange(roomId);
      }

      void load();
      if (!view.closest('dialog')?.open) return;
      status.replaceChildren('正在读取当前发布状态…');
      try {
        if (!await readLatest()) return;
      } catch (failure) {
        if (failure.name === 'AbortError') throw failure;
        throw new Error('操作已确认，暂时无法读取当前发布状态。请重试读取。');
      }

      pendingPublication = undefined;
      const revision = current.published_revision;
      if (operation.action === 'withdraw') {
        success.textContent = revision == null ? '已撤回脚本，草稿仍可编辑。' : `已确认撤回请求。当前已发布 v${revision}。`;
      } else if (revision == null) {
        success.textContent = '已确认发布请求。当前未发布。';
      } else {
        success.textContent = revision === operation.receipt.data?.published_revision
          ? `脚本 v${revision} 已发布。` : `已确认发布请求。当前已发布 v${revision}。`;
      }
      success.hidden = false;
    }

    lines.addEventListener('input', drawPreview);
    form.addEventListener('submit', (event) => {
      event.preventDefault();
      submit(save, async () => {
        const draft = draftValues();
        if (!draft.label) throw new Error('请填写脚本名称。');
        if ([...draft.label].length > 80) throw new Error('脚本名称最多 80 字。');
        if (!Number.isInteger(draft.interval_seconds) || draft.interval_seconds < 0 || draft.interval_seconds > 3600) throw new Error('轮间等待须为 0 至 3600 的整数秒。');
        if (!draft.lines.length || draft.lines.length > 30) throw new Error('请填写 1 至 30 条讲解短句。');
        const longLine = draft.lines.findIndex((line) => [...line].length > 28);
        if (longLine >= 0) throw new Error(`第 ${longLine + 1} 条短句超过 28 字。`);
        const body = current ? draftChanges(current, draft) : { ...draft, room_id: roomId };
        if (current && !Object.keys(body).length) { success.textContent = '草稿已保存。'; success.hidden = false; return; }
        if (current && !etag) throw new Error('缺少脚本版本，请重新打开后再保存。');
        const response = current
          ? await api(`/narration/${encodeURIComponent(current.id)}`, { method: 'PATCH', body, headers: { 'If-Match': etag } })
          : await api('/narration', { method: 'POST', body, headers: { 'Idempotency-Key': getKey(JSON.stringify(body)) } });
        await accept(response, `草稿 v${response.data.draft_revision} 已保存。`);
      });
    });
    drawPreview();
    drawStatus();
  }

  room.addEventListener('change', load);
  updateRooms();
  return { updateRooms, load, element: panel('直播讲解', '按房间配置一份讲解脚本，在 Android 现场启停。',
    el('div', { class: 'stack' }, el('div', { class: 'surface-body' }, field('讲解直播间', room)), record), edit) };
}
