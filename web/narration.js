import { idempotencyKey } from './api.js';
import { el, options, field, button, panel, facts, empty, notice, errorArea, run, datetime, pill, query, showDialog, message } from './ui.js';

const cadence = (seconds) => seconds === 0 ? '轮间不等待' : `每轮后等待 ${seconds} 秒`;
const hasNewDraft = (script) => script.published_revision !== script.draft_revision;

function versions(script) {
  return el('div', { class: 'version-badges' },
    script.published_revision != null && pill('active', `已发布 v${script.published_revision}`),
    hasNewDraft(script) && pill('', `草稿 v${script.draft_revision}`));
}

function matchesDraft(script, draft) {
  return script?.label === draft.label && script.interval_seconds === draft.interval_seconds
    && JSON.stringify(script.lines) === JSON.stringify(draft.lines);
}

export function narrationPanel(api, getRooms, getDefaultRoom) {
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
        ...(hasNewDraft(script) ? [['草稿内容', `${script.label} · ${script.lines.length} 条短句`], ['草稿节奏', cadence(script.interval_seconds)]] : []),
        ...(script.published_revision != null ? [
          ['发布内容', `${script.published_label} · ${script.published_line_count} 条短句`],
          ['发布节奏', cadence(script.published_interval_seconds)],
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
    const status = notice('');
    const preview = el('ol', { class: 'narration-line-preview' });
    const review = el('details', { class: 'narration-review' }, el('summary', {}, '预览草稿顺序'), preview);
    const error = errorArea();
    const success = notice('');
    success.hidden = true;
    const save = el('button', { type: 'submit', class: 'btn btn-primary' }, '保存讲解草稿');
    const publish = button('发布已保存的脚本', () => submit(publish, () => setPublication('publish')));
    const withdraw = button('撤回脚本', () => submit(withdraw, () => setPublication('withdraw')), 'btn-danger');
    const form = el('form', { class: 'form' }, el('p', { class: 'muted' }, roomLabel), status,
      field('脚本名称', name), field('讲解短句', lines, '每行一条，按从上到下播放。共 1 至 30 条短句，每条最多 28 字。'),
      review, field('轮间等待（秒）', interval, '0 至 3600 秒。0 表示一轮播完后无需等待。'), success, error,
      el('div', { class: 'actions' }, save, publish, withdraw));
    view.replaceChildren(form);
    let busy = false;
    const requestKeys = new Map();

    function shortLines() { return lines.value.split('\n').map((line) => line.trim()).filter(Boolean); }

    function drawPreview() {
      const sentences = shortLines();
      preview.replaceChildren(...sentences.map((line) => el('li', {}, line)));
      review.hidden = !sentences.length;
    }

    function drawStatus() {
      status.replaceChildren(current ? versions(current) : '新脚本 · 草稿尚未保存');
      if (current?.published_revision != null) status.append(el('p', { class: 'small' },
        `${current.published_label} · ${current.published_line_count} 条 · ${cadence(current.published_interval_seconds)} · 发布于 ${datetime(current.published_at)}`));
      publish.hidden = !current;
      publish.disabled = Boolean(current && !hasNewDraft(current));
      withdraw.hidden = current?.published_revision == null;
      withdraw.disabled = false;
    }

    function draftValues() {
      return { label: name.value.trim(), lines: shortLines(), interval_seconds: interval.valueAsNumber };
    }

    function getKey(fingerprint) {
      if (!requestKeys.has(fingerprint)) requestKeys.set(fingerprint, idempotencyKey());
      return requestKeys.get(fingerprint);
    }

    async function submit(control, perform) {
      if (busy) return;
      busy = true;
      for (const action of [save, publish, withdraw]) if (action !== control) action.disabled = true;
      success.hidden = true;
      try {
        await run(control, error, async () => {
          try { await perform(); }
          catch (failure) {
            if (failure.status !== 412 || !current) throw failure;
            ({ data: current, etag } = await api(`/narration/${encodeURIComponent(current.id)}`));
            await load();
            throw new Error(`服务器草稿已更新为 v${current.draft_revision}，名称为「${current.label}」，共 ${current.lines.length} 条短句，${cadence(current.interval_seconds)}。本次输入已保留，核对后可再次保存。`);
          }
        });
      } finally { busy = false; save.disabled = false; drawStatus(); }
    }

    async function accept(response, confirmation) {
      ({ data: current, etag } = response);
      success.textContent = confirmation;
      success.hidden = false;
      await load();
    }

    async function setPublication(action) {
      if (action === 'publish' && !matchesDraft(current, draftValues())) throw new Error('请先保存当前修改，再发布脚本。');
      if (!etag) throw new Error('缺少脚本版本，请重新打开后再操作。');
      const path = `/narration/${encodeURIComponent(current.id)}/${action}`;
      const fingerprint = `${path}:${etag}`;
      const response = await api(path, { method: 'POST', headers: { 'If-Match': etag, 'Idempotency-Key': getKey(fingerprint) } });
      requestKeys.delete(fingerprint);
      await accept(response, action === 'publish' ? `脚本 v${response.data.published_revision} 已发布。` : '已撤回脚本，草稿仍可编辑。');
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
        if (matchesDraft(current, draft)) { success.textContent = '草稿已保存。'; success.hidden = false; return; }
        if (current && !etag) throw new Error('缺少脚本版本，请重新打开后再保存。');
        const body = current ? draft : { ...draft, room_id: roomId };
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
