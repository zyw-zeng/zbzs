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

function knowledgePill(item) {
  if (item.knowledge_status === 'confirmed') return pill('confirmed', '知识库已确认');
  if (item.knowledge_status === 'draft') return pill('', '知识库待核对');
  return pill('', '未补全知识库');
}

function sameDraft(item, draft) {
  return item?.product === draft.product && item?.fact === draft.fact
    && Object.is(Date.parse(item.expires_at), Date.parse(draft.expires_at));
}

const KB_LABELS = [
  ['category', '类目'], ['brand_origin', '品牌 / 产地'], ['specs', '规格'],
  ['selling_points', '核心卖点'], ['audience_scenes', '适用人群 / 场景'], ['material', '材质 / 工艺'],
  ['care', '使用 / 保养注意'], ['differentiation', '差异化对比'],
];

export function knowledgePanel(api, getRooms, getDefaultRoom, onManageNarration) {
  const getAuthorized = () => getRooms().filter((room) => room.authorized).map((room) => [room.id, room.label || room.room_key]);
  const roomFilter = el('select', { 'aria-label': '按直播间筛选商品' });
  const results = el('div');
  const create = button('新增商品', () => openEditor(), 'btn-small');
  let rows = [];
  let sequence = 0;

  function updateRooms() {
    const selected = roomFilter.value;
    roomFilter.replaceChildren(...options([['', '全部直播间'], ...getRooms().map((room) => [room.id, room.label || room.room_key])], selected));
    create.disabled = !getAuthorized().length;
  }

  async function load(cursor) {
    const current = ++sequence;
    results.replaceChildren(empty('正在读取商品…'));
    try {
      const { data } = await api(`/products${query({ room_id: roomFilter.value, cursor, limit: 25 })}`);
      if (current !== sequence) return;
      rows = cursor ? [...rows, ...data.items] : data.items;
      if (!rows.length) {
        results.replaceChildren(empty(getAuthorized().length ? '暂无商品。' : '添加授权直播间后可新增商品。'));
        return;
      }
      const labels = new Map(getRooms().map((room) => [room.id, room.label || room.room_key]));
      results.replaceChildren(table(['商品', '直播间', '知识库', '版本', '操作'], rows.map((item) => [
        el('div', {}, item.product, el('div', { class: 'muted small' }, item.fact)),
        labels.get(item.room_id) || '历史直播间',
        knowledgePill(item), versionBadges(item),
        el('div', { class: 'actions' },
          button('编辑', () => openEditor(item.id), 'btn-small'),
          button('话术', () => onManageNarration?.(item.id), 'btn-small')),
      ])));
      if (data.next_cursor) results.append(el('div', { class: 'pager' }, button('加载更多', () => load(data.next_cursor), 'btn-small')));
    } catch (error) {
      if (current === sequence && error.name !== 'AbortError') results.replaceChildren(notice(message(error), 'inline-error'), button('重试', () => load(cursor)));
    }
  }

  async function openEditor(id) {
    const view = el('div', { class: 'stack' }, empty('正在读取商品…'));
    showDialog(id ? '编辑商品' : '新增商品', view);
    let item, etag;
    try {
      if (id) ({ data: item, etag } = await api(`/products/${encodeURIComponent(id)}`));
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
    const product = el('input', { required: true, value: item?.product || '', placeholder: '如：轻行折叠椅' });
    const fact = el('textarea', { required: true, rows: '3', value: item?.fact || '' });
    const expiry = el('input', { type: 'datetime-local', value: expiryInput(item?.expires_at) });
    const feedback = notice('');
    feedback.hidden = true;
    const error = errorArea();
    const version = el('div', { class: 'notice form-version', role: 'status' });
    const save = el('button', { type: 'submit', class: 'btn btn-primary' }, '保存草稿');
    const publish = button('发布', () => act(publish, () => changePublication('publish')));
    const withdraw = button('撤回发布', () => act(withdraw, () => changePublication('withdraw')), 'btn-danger');
    const form = el('form', { class: 'form' }, field('适用直播间', room), version, field('商品名', product),
      field('商品事实 / 卖点', fact, '写清楚用途、材质、卖点、适用人群等，便于 AI 补全核实。示例：轻量便携，可折叠，含收纳袋，适合露营。'),
      field('到期时间', expiry, '北京时间。留空表示无固定到期时间。'), feedback, error, el('div', { class: 'actions' }, save, publish, withdraw));
    view.replaceChildren(form);
    const requestKeys = new Map();
    let busy = false;

    function syncStatus() {
      room.disabled = Boolean(item);
      publish.hidden = !item;
      withdraw.hidden = item?.published_revision == null;
      save.disabled = false;
      publish.disabled = item?.published_revision != null && !distinctDraft(item);
      withdraw.disabled = false;
      version.replaceChildren(item ? versionBadges(item) : '新商品 · 草稿尚未保存');
      if (item?.published_revision != null) {
        const until = publishedExpiry(item);
        version.append(el('span', { class: 'small' }, until ? `发布版本有效至 ${datetime(until)}` : '发布版本无固定到期时间'));
      }
    }

    function formValues() {
      return {
        product: product.value.trim(), fact: fact.value.trim(),
        expires_at: expiry.value === expiryInput(item?.expires_at) ? item?.expires_at ?? null
          : (expiry.value ? new Date(`${expiry.value}+08:00`).toISOString() : null),
      };
    }

    function saveInput(body) {
      if (!body.product || !body.fact) throw new Error('请填写商品名和商品事实。');
      if ([...body.product].length > 80) throw new Error('商品名最多 80 字。');
      if ([...body.fact].length > 200) throw new Error('商品事实最多 200 字。');
    }

    function requestKey(fingerprint) {
      if (!requestKeys.has(fingerprint)) requestKeys.set(fingerprint, idempotencyKey());
      return requestKeys.get(fingerprint);
    }

    async function act(control, execute) {
      if (busy) return;
      busy = true;
      for (const action of [save, publish, withdraw]) if (action !== control) action.disabled = true;
      feedback.hidden = true;
      try {
        await run(control, error, async () => {
          try { await execute(); }
          catch (failure) {
            if (failure.status !== 412 || !item) throw failure;
            ({ data: item, etag } = await api(`/products/${encodeURIComponent(item.id)}`));
            throw new Error(`商品已更新至草稿 v${item.draft_revision}，本次输入已保留。核对后可再次保存。`);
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
      if (action === 'publish' && !sameDraft(item, formValues())) throw new Error('请先保存当前修改，再发布商品。');
      if (!etag) throw new Error('缺少商品版本，请重新打开该商品。');
      const path = `/products/${encodeURIComponent(item.id)}/${action}`;
      const response = await api(path, { method: 'POST', headers: { 'If-Match': etag, 'Idempotency-Key': requestKey(path + etag) } });
      await saved(response, action === 'publish' ? `商品 v${response.data.published_revision} 已发布。` : '已撤回发布，草稿仍可编辑。');
    }

    form.addEventListener('submit', (event) => {
      event.preventDefault();
      act(save, async () => {
        const draft = formValues();
        saveInput(draft);
        if (item && sameDraft(item, draft)) { feedback.textContent = `草稿 v${item.draft_revision} 已保存。`; feedback.hidden = false; return; }
        if (item && !etag) throw new Error('缺少商品版本，请重新打开该商品。');
        const body = item ? draft : { ...draft, room_id: room.value };
        const response = item
          ? await api(`/products/${encodeURIComponent(item.id)}`, { method: 'PATCH', body, headers: { 'If-Match': etag } })
          : await api('/products', { method: 'POST', body, headers: { 'Idempotency-Key': requestKey(JSON.stringify(body)) } });
        await saved(response, `草稿 v${response.data.draft_revision} 已保存。`);
      });
    });

    // AI 补全核实知识库
    if (item) {
      const enrichArea = el('div', { class: 'notice knowledge-review' });
      const enrich = button('AI 补全核实知识库', () => run(enrich, error, async () => {
        const response = await api(`/products/${encodeURIComponent(item.id)}/enrich`, { method: 'POST', headers: { 'Idempotency-Key': idempotencyKey() } });
        ({ data: item, etag } = response);
        renderKnowledge();
        feedback.textContent = '知识库已补全，请核对后确认。';
        feedback.hidden = false;
      }), 'btn-small');
      const confirmKnowledge = button('确认知识库', () => run(confirmKnowledge, error, async () => {
        const response = await api(`/products/${encodeURIComponent(item.id)}/knowledge`, { method: 'POST', body: {}, headers: { 'Idempotency-Key': idempotencyKey() } });
        ({ data: item, etag } = response);
        renderKnowledge();
        feedback.textContent = '知识库已确认。';
        feedback.hidden = false;
      }), 'btn-small');
      function renderKnowledge() {
        const knowledge = item.knowledge;
        enrichArea.replaceChildren(
          el('strong', {}, `商品知识库（${knowledgePill(item).textContent}）`),
          ...(knowledge ? KB_LABELS.map(([key, label]) => {
            const value = knowledge[key];
            const text = Array.isArray(value) ? value.join('；') : (value || '');
            return el('div', { class: 'kb-row' }, el('b', {}, label + '：'), el('span', {}, text || '—'));
          }) : [el('p', { class: 'muted' }, '尚未补全知识库，点击「AI 补全核实知识库」。')]),
          el('div', { class: 'actions' }, enrich, confirmKnowledge),
        );
      }
      form.append(el('hr'), enrichArea);
      renderKnowledge();
    }

    syncStatus();
  }

  roomFilter.addEventListener('change', () => load());
  updateRooms();
  return { updateRooms, load, element: panel('商品', '录入商品名 + 卖点 → AI 补全核实知识库 → 生成讲解话术。',
    el('div', { class: 'stack' }, el('div', { class: 'surface-body' }, field('筛选直播间', roomFilter)), results), create) };
}
