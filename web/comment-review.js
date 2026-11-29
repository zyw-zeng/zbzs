import { idempotencyKey } from './api.js';
import { button, datetime, el, empty, errorArea, facts, field, message, query, table } from './ui.js';

const reasons = { no_match: '未找到已审答复', model_abstained: '模型未选中可用资料' };

export function commentReviewPanel(api, endpoint, sessionId) {
  const readError = errorArea();
  const writeError = errorArea();
  const readStatus = el('p', { class: 'muted small', role: 'status', hidden: true });
  const feedback = el('div', { class: 'notice', role: 'status', hidden: true });
  const list = el('div');
  const refresh = button('刷新漏答', () => load(true), 'btn-small');
  const more = button('加载更多', () => load(false), 'btn-small');
  const retry = button('重试', () => load(retryFromStart), 'btn-small');
  more.hidden = retry.hidden = true;

  const question = el('input', { name: 'question', required: true, maxlength: 200, autocomplete: 'off' });
  const answer = el('textarea', { name: 'answer', required: true, maxlength: 1000, rows: 3, autocomplete: 'off' });
  const roomLabel = el('span');
  const save = el('button', { class: 'btn btn-primary', type: 'submit' }, '保存草稿');
  const cancel = button('取消', () => closeEditor(), 'btn-small');
  const editor = el('form', { class: 'form', hidden: true, autocomplete: 'off', onsubmit: saveDraft },
    el('h4', {}, '创建常用回复草稿'), facts([['适用直播间', roomLabel]]),
    field('整理后的问题', question, '请提炼通用问法，去掉观众姓名、联系方式等个人信息。'),
    field('答复', answer), writeError, el('div', { class: 'actions' }, save, cancel));
  const summary = el('summary', {}, '漏答复盘');
  const element = el('details', { class: 'pipeline-trace', hidden: true }, summary,
    el('div', { class: 'pipeline-trace-body stack' },
      el('p', { class: 'muted small' }, '查看本场没有可用答复依据的评论。可整理成常用回复草稿，发布前不会参与播报。触发保护而转人工的评论不在此列。时间为北京时间。'),
      el('div', { class: 'actions' }, refresh, retry), readStatus, readError, list,
      el('div', { class: 'actions' }, more), editor, feedback));

  let roomId;
  let selected;
  let activeRead;
  let activeWrite;
  let loaded = false;
  let cursor = null;
  let retryFromStart = true;
  const items = new Map();
  const saved = new Map();
  const writeKeys = new Map();
  const attached = () => element.isConnected && Boolean(element.closest('dialog')?.open);

  function drawRows() {
    list.replaceChildren(items.size ? table(['接收时间', '评论', '未答原因', '操作'], Array.from(items.values(), (row) => [
      datetime(row.received_at), el('div', { class: 'decision-text' }, row.text ?? '评论正文已清理'),
      Object.hasOwn(reasons, row.reason_code) ? reasons[row.reason_code] : '暂无原因记录',
      saved.has(row.id) ? draftLink(saved.get(row.id)) : row.text?.trim() && el('button', {
        type: 'button', class: 'btn btn-small', 'data-review-id': row.id, disabled: Boolean(selected),
        onclick: () => select(row),
      }, '创建常用回复草稿'),
    ])) : empty('本场暂无漏答评论记录。'));
  }

  function draftLink(id) {
    return el('a', { href: `#/merchant${query({ faq_id: id })}` }, '打开草稿');
  }

  function select(row) {
    if (selected) return;
    selected = row.id;
    for (const action of list.querySelectorAll('[data-review-id]')) action.disabled = true;
    editor.hidden = false;
    feedback.hidden = true;
    question.focus();
  }

  function closeEditor(draftId) {
    const original = selected;
    selected = null;
    editor.reset();
    editor.hidden = true;
    writeError.hidden = true;
    drawRows();
    if (draftId) {
      const link = draftLink(draftId);
      feedback.replaceChildren('草稿已保存。', ' ', link);
      feedback.hidden = false;
      link.focus();
    } else {
      (list.querySelector(`[data-review-id="${CSS.escape(original)}"]`) || summary).focus();
    }
  }

  async function load(fromStart) {
    if (!attached() || !element.open || !roomId || activeRead || (!fromStart && !cursor)) return;
    const pageCursor = fromStart ? null : cursor;
    const request = new AbortController();
    activeRead = request;
    const current = () => attached() && element.open && activeRead === request && !request.signal.aborted;
    readError.hidden = retry.hidden = true;
    refresh.disabled = more.disabled = true;
    readStatus.hidden = false;
    readStatus.textContent = '正在读取漏答评论…';
    try {
      const { data } = await api(`${endpoint}/comment-review${query({ limit: 20, cursor: pageCursor })}`, { signal: request.signal });
      if (!current()) return;
      if (data?.session_id !== sessionId || data.room_id !== roomId || !Array.isArray(data.items)
          || (data.next_cursor != null && (typeof data.next_cursor !== 'string' || data.next_cursor === pageCursor))) {
        throw new Error('返回的漏答评论与本场查询不一致，请重试。');
      }
      if (fromStart) items.clear();
      for (const row of data.items) {
        if (Object.hasOwn(reasons, row.reason_code)) items.set(row.id, row);
      }
      cursor = data.next_cursor;
      loaded = true;
      drawRows();
    } catch (error) {
      if (!current() || error.name === 'AbortError') return;
      retryFromStart = fromStart;
      readError.textContent = loaded ? `${message(error)} 下方保留上次读取的记录。` : message(error);
      readError.hidden = retry.hidden = false;
    } finally {
      if (activeRead === request) {
        activeRead = null;
        readStatus.hidden = true;
        refresh.disabled = more.disabled = false;
        more.hidden = !cursor || !retry.hidden;
      }
    }
  }

  async function saveDraft(event) {
    event.preventDefault();
    if (!attached() || !selected || activeWrite) return;
    writeError.hidden = true;
    const body = { room_id: roomId, question: question.value.trim(), answer: answer.value.trim() };
    if (!body.question || !body.answer) {
      writeError.textContent = '请填写整理后的问题和答复。';
      writeError.hidden = false;
      return;
    }
    const fingerprint = JSON.stringify([selected, body]);
    const key = writeKeys.get(fingerprint) || idempotencyKey();
    writeKeys.set(fingerprint, key);
    const request = new AbortController();
    activeWrite = request;
    for (const control of editor.elements) control.disabled = true;
    save.textContent = '正在保存…';
    try {
      const { data } = await api('/faq', {
        method: 'POST', body, headers: { 'Idempotency-Key': key }, signal: request.signal,
      });
      if (!attached() || request.signal.aborted) return;
      if (!data?.id || data.room_id !== roomId || data.published_revision != null) {
        throw new Error('暂未能确认草稿保存结果，请使用原内容重试。');
      }
      writeKeys.delete(fingerprint);
      saved.set(selected, data.id);
      closeEditor(data.id);
    } catch (error) {
      if (error.code === 'idempotency_conflict') writeKeys.delete(fingerprint);
      if (attached() && !request.signal.aborted && error.name !== 'AbortError') {
        writeError.textContent = message(error);
        writeError.hidden = false;
      }
    } finally {
      activeWrite = null;
      for (const control of editor.elements) control.disabled = false;
      save.textContent = '保存草稿';
    }
  }

  function cancelRead() {
    activeRead?.abort();
    activeRead = null;
    readStatus.hidden = true;
    refresh.disabled = more.disabled = false;
  }

  element.addEventListener('toggle', () => {
    if (!element.open) cancelRead();
    else if (!loaded && retry.hidden) load(true);
  });

  return {
    element,
    setRoom(id, name) {
      if (!id || (roomId && roomId !== id)) return;
      roomId = id;
      roomLabel.textContent = name || '本场直播间';
      element.hidden = false;
    },
    mount() {
      const dialog = element.closest('dialog');
      const observer = new MutationObserver(disposeIfDetached);
      observer.observe(dialog.querySelector('#dialog-content'), { childList: true });
      dialog.addEventListener('close', disposeIfDetached);
      function disposeIfDetached() {
        if (attached()) return;
        cancelRead();
        activeWrite?.abort();
        observer.disconnect();
        dialog.removeEventListener('close', disposeIfDetached);
      }
    },
  };
}
