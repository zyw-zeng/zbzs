import { idempotencyKey } from './api.js';
import {
  el, options, field, button, panel, table, empty, notice, errorArea, run, datetime, pill, query, showDialog, message,
} from './ui.js';

const shanghaiInput = new Intl.DateTimeFormat('sv-SE', {
  timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
});

function expiryInput(value) {
  const time = Date.parse(value);
  return Number.isFinite(time) ? shanghaiInput.format(new Date(time)).replace(' ', 'T') : '';
}

function distinctDraft(item) {
  return item.published_revision == null || item.published_revision !== item.draft_revision;
}

function publishedExpiry(item) {
  return item.published_expires_at ?? (item.published_revision === item.draft_revision ? item.expires_at : null);
}

function versionBadges(item) {
  const expires = publishedExpiry(item);
  const expired = expires && Date.parse(expires) <= Date.now();
  return el('div', { class: 'version-badges' },
    item.published_revision != null && pill(expired ? 'expired' : 'active', `${expired ? '已过期' : '已发布'} v${item.published_revision}`),
    distinctDraft(item) && pill('', `草稿 v${item.draft_revision}`));
}

function sameDraft(item, draft) {
  return item?.product === draft.product && item?.topic === draft.topic && item?.answer === draft.answer
    && JSON.stringify(item.keywords || []) === JSON.stringify(draft.keywords)
    && Object.is(Date.parse(item.expires_at), Date.parse(draft.expires_at));
}

export function knowledgePanel(api, getRooms, getDefaultRoom) {
  const getAuthorized = () => getRooms().filter((room) => room.authorized).map((room) => [room.id, room.label || room.room_key]);
  const roomFilter = el('select', { 'aria-label': '按直播间筛选商品资料' });
  const results = el('div');
  const create = button('新增资料', () => openEditor(), 'btn-small');
  let rows = [];
  let sequence = 0;

  function updateRooms() {
    const selected = roomFilter.value;
    roomFilter.replaceChildren(...options([['', '全部直播间'], ...getRooms().map((room) => [room.id, room.label || room.room_key])], selected));
    create.disabled = !getAuthorized().length;
  }

  async function load(cursor) {
    const current = ++sequence;
    results.replaceChildren(empty('正在读取商品资料…'));
    try {
      const { data } = await api(`/knowledge${query({ room_id: roomFilter.value, cursor, limit: 25 })}`);
      if (current !== sequence) return;
      rows = cursor ? [...rows, ...data.items] : data.items;
      if (!rows.length) {
        results.replaceChildren(empty(getAuthorized().length ? '暂无商品资料。' : '添加授权直播间后可新建商品资料。'));
        return;
      }
      const labels = new Map(getRooms().map((room) => [room.id, room.label || room.room_key]));
      results.replaceChildren(table(['商品 / 主题', '直播间', '版本', '操作'], rows.map((item) => [
        el('div', {}, item.product, el('div', { class: 'muted small' }, item.topic)), labels.get(item.room_id) || '历史直播间',
        versionBadges(item), button('编辑', () => openEditor(item.id), 'btn-small'),
      ])));
      if (data.next_cursor) results.append(el('div', { class: 'pager' }, button('加载更多', () => load(data.next_cursor), 'btn-small')));
    } catch (error) {
      if (current === sequence && error.name !== 'AbortError') results.replaceChildren(notice(message(error), 'inline-error'), button('重试', () => load(cursor)));
    }
  }

  async function openEditor(id) {
    const view = el('div', { class: 'stack' }, empty('正在读取商品资料…'));
    showDialog(id ? '编辑商品资料' : '新建商品资料', view);
    let item, etag;
    try {
      if (id) ({ data: item, etag } = await api(`/knowledge/${encodeURIComponent(id)}`));
      if (!view.closest('dialog')?.open) return;
    } catch (error) {
      if (view.closest('dialog')?.open) view.replaceChildren(notice(message(error), 'inline-error'), button('重试', () => openEditor(id)));
      return;
    }

    const roomChoices = getAuthorized();
    const initialRoom = item?.room_id || roomFilter.value || getDefaultRoom() || '';
    if (item?.room_id && !roomChoices.some(([value]) => value === item.room_id)) {
      const archived = getRooms().find((room) => room.id === item.room_id);
      roomChoices.push([item.room_id, archived?.label || '历史直播间']);
    }
    const room = el('select', { required: true, disabled: Boolean(item) }, options([['', '选择已授权的直播间', true], ...roomChoices], initialRoom));
    const product = el('input', { required: true, value: item?.product || '' });
    const topic = el('input', { required: true, value: item?.topic || '' });
    const keywords = el('textarea', { required: true, rows: '2' }, item?.keywords?.join('\n') || '');
    const answer = el('textarea', { required: true, rows: '3' }, item?.answer || '');
    const expiry = el('input', { type: 'datetime-local', value: expiryInput(item?.expires_at) });
    const feedback = notice('');
    feedback.hidden = true;
    const error = errorArea();
    const version = el('div', { class: 'notice form-version', role: 'status' });
    const save = el('button', { type: 'submit', class: 'btn btn-primary' }, '保存草稿');
    const publish = button('发布已保存的资料', () => act(publish, () => changePublication('publish')));
    const withdraw = button('撤回发布', () => act(withdraw, () => changePublication('withdraw')), 'btn-danger');
    const form = el('form', { class: 'form' }, field('适用直播间', room), version, field('商品', product), field('主题', topic),
      field('关键词', keywords, '每行一个，可填 1 至 20 个。'),
      field('审核答复', answer, '最多 56 字。命中资料时可使用这段答复。'),
      field('资料到期时间', expiry, '北京时间。留空表示无固定到期时间。'), feedback, error, el('div', { class: 'actions' }, save, publish, withdraw));
    view.replaceChildren(form);
    const requestKeys = new Map();
    let busy = false;

    function syncStatus() {
      if (item?.room_id) room.value = item.room_id;
      room.disabled = Boolean(item);
      publish.hidden = !item;
      withdraw.hidden = item?.published_revision == null;
      save.disabled = false;
      publish.disabled = item?.published_revision != null && !distinctDraft(item);
      withdraw.disabled = false;
      version.replaceChildren(item ? versionBadges(item) : '新资料 · 草稿尚未保存');
      if (item?.published_revision != null) {
        const until = publishedExpiry(item);
        version.append(el('span', { class: 'small' }, until ? `发布版本有效至 ${datetime(until)}` : '发布版本无固定到期时间'));
      }
    }

    function formValues() {
      return {
        product: product.value.trim(), topic: topic.value.trim(), answer: answer.value.trim(),
        keywords: [...new Set(keywords.value.split('\n').map((word) => word.trim()).filter(Boolean))],
        expires_at: expiry.value === expiryInput(item?.expires_at) ? item?.expires_at ?? null
          : (expiry.value ? new Date(`${expiry.value}+08:00`).toISOString() : null),
      };
    }

    function saveInput(body) {
      if (!body.product || !body.topic || !body.keywords.length || !body.answer) throw new Error('请填写商品、主题、关键词和审核答复。');
      if ([...body.product].length > 80 || [...body.topic].length > 80) throw new Error('商品和主题各最多 80 字。');
      if (body.keywords.length > 20) throw new Error('最多填写 20 个关键词。');
      if ([...body.answer].length > 56) throw new Error('审核答复最多 56 字。');
    }

    function requestKey(fingerprint) {
      if (!requestKeys.has(fingerprint)) requestKeys.set(fingerprint, idempotencyKey());
      return requestKeys.get(fingerprint);
    }

    async function act(control, execute) {
      if (busy) return;
      busy = true;
      room.disabled = true;
      for (const action of [save, publish, withdraw]) {
        if (action !== control) action.disabled = true;
      }
      feedback.hidden = true;
      try {
        await run(control, error, async () => {
          try { await execute(); }
          catch (failure) {
            if (failure.status !== 412 || !item) throw failure;
            ({ data: item, etag } = await api(`/knowledge/${encodeURIComponent(item.id)}`));
            throw new Error(`资料已更新至草稿 v${item.draft_revision}，本次输入已保留。服务器主题为「${item.topic}」，答复为「${item.answer}」。核对后可再次保存。`);
          }
        });
      } finally { busy = false; syncStatus(); }
    }

    async function saved(response, text) {
      ({ data: item, etag } = response);
      feedback.textContent = text;
      feedback.hidden = false;
      await load();
    }

    async function changePublication(action) {
      if (action === 'publish' && !sameDraft(item, formValues())) throw new Error('请先保存当前修改，再发布资料。');
      if (!etag) throw new Error('缺少资料版本，请重新打开该条资料。');
      const path = `/knowledge/${encodeURIComponent(item.id)}/${action}`;
      const fingerprint = path + etag;
      const response = await api(path, { method: 'POST', headers: { 'If-Match': etag, 'Idempotency-Key': requestKey(fingerprint) } });
      requestKeys.delete(fingerprint);
      await saved(response, action === 'publish' ? `资料 v${response.data.published_revision} 已发布。` : '已撤回发布，草稿仍可编辑。');
    }

    form.addEventListener('submit', (event) => {
      event.preventDefault();
      act(save, async () => {
        const draft = formValues();
        saveInput(draft);
        if (item && sameDraft(item, draft)) {
          feedback.textContent = `草稿 v${item.draft_revision} 已保存。`;
          feedback.hidden = false;
          return;
        }
        if (item && !etag) throw new Error('缺少资料版本，请重新打开该条资料。');
        const keywordInput = keywords.value;
        const body = item ? draft : { ...draft, room_id: room.value };
        const response = item
          ? await api(`/knowledge/${encodeURIComponent(item.id)}`, { method: 'PATCH', body, headers: { 'If-Match': etag } })
          : await api('/knowledge', { method: 'POST', body, headers: { 'Idempotency-Key': requestKey(JSON.stringify(body)) } });
        if (keywords.value === keywordInput) keywords.value = response.data.keywords.join('\n');
        await saved(response, `草稿 v${response.data.draft_revision} 已保存。`);
      });
    });
    syncStatus();
  }

  roomFilter.addEventListener('change', () => load());
  updateRooms();
  return { updateRooms, load, element: panel('商品资料', '为常用回复未覆盖的问题提供已审核的商品事实。',
    el('div', { class: 'stack' }, el('div', { class: 'surface-body' }, field('筛选直播间', roomFilter)), results), create) };
}
