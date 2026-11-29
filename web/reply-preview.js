import { datetime, el, errorArea, facts, field, options, showDialog } from './ui.js';

const ruleReasons = {
  faq_match: '命中已发布常用回复', product_fact_match: '命中已发布商品资料',
  ambiguous_faq: '有多条常用回复匹配', ambiguous_fact: '商品资料匹配有歧义',
  fact_expired: '匹配的商品资料已到期', no_match: '未找到可用的已审答复',
};
const sourceTypes = { faq: '常用回复', product_fact: '商品资料' };
const modelModes = { off: '关闭', observe: '观察（仅记录候选）', assist: '辅助（可采用已审资料）' };
const modelStatuses = {
  not_applicable: '该规则结果无需进入候选筛选', disabled: '模型辅助已关闭',
  forbidden: '房间未获准使用外部模型', model_sensitive_input: '输入未通过模型文本检查',
  no_candidate: '当前没有可用的已发布候选主题', eligible: '找到可供筛选的已发布候选主题',
};

function previewResult(data, roomId) {
  const { rule, model } = data || {};
  if (data?.room_id !== roomId || !['speak', 'handoff'].includes(rule?.action) || !Object.hasOwn(ruleReasons, rule.reason_code)
    || !Object.hasOwn(modelModes, model?.mode) || !Object.hasOwn(modelStatuses, model?.status)) {
    throw new Error('Invalid reply preview result');
  }
  const evidence = rule.evidence;
  const basis = evidence && Object.hasOwn(sourceTypes, evidence.type)
    ? [sourceTypes[evidence.type], Number.isInteger(evidence.revision) && `v${evidence.revision}`, evidence.product, evidence.topic]
      .filter(Boolean).join(' · ')
    : null;
  const answer = rule.action === 'speak' && typeof rule.answer === 'string' && rule.answer;
  const roomMode = data.allow_playback === true ? '可值守播报' : data.allow_playback === false ? '仅影子观察' : '播报权限未确认';
  const topics = model.status === 'eligible' && Array.isArray(model.candidate_topics)
    ? model.candidate_topics.filter((topic) => typeof topic === 'string').slice(0, 8) : [];
  return [
    el('h3', {}, '试算结果'),
    facts([['房间授权', roomMode], ['规则结果', rule.action === 'speak' ? '匹配已审答复' : '转人工'],
      ['判断依据', ruleReasons[rule.reason_code]], ...(basis ? [['引用版本', basis]] : []),
      ...(rule.expires_at ? [['答复有效期（北京时间）', datetime(rule.expires_at)]] : []),
      ['试算时间（北京时间）', datetime(data.as_of)]]),
    answer && el('div', { class: 'stack' }, el('strong', {}, '已审答复'),
      el('p', { class: 'notice', style: 'white-space: pre-wrap; overflow-wrap: anywhere' }, answer)),
    el('h3', {}, '本地模型候选'),
    facts([['已保存的模型模式', modelModes[model.mode]], ['候选判断', modelStatuses[model.status]]]),
    topics.length > 0 && el('ul', {}, topics.map((topic) => el('li', {}, topic))),
  ];
}

function previewError(error) {
  if (error.status === 403) return '该直播间当前没有有效授权，请刷新房间授权后重试。';
  if (error.status === 404 && error.code === 'resource_not_found') return '该直播间已不可用，请刷新房间授权后重试。';
  if ([404, 405].includes(error.status)) return '当前服务版本暂未提供回复试算，请联系管理员。';
  if (error.name === 'TypeError') return '网络连接异常，请重试。';
  return '暂未能确认试算结果，请重试。';
}

export function showReplyPreview(api, rooms, preferredRoom, signal) {
  const choices = rooms.filter((room) => room.authorized).map((room) => [room.id, room.label || room.room_key]);
  if (signal.aborted || !choices.length) return;
  const chosen = choices.some(([id]) => id === preferredRoom) ? preferredRoom : '';
  const room = el('select', { name: 'room_id', required: true },
    options([['', '请选择直播间', true], ...choices], chosen));
  const text = el('textarea', { name: 'text', rows: 3, required: true, autocomplete: 'off' });
  const submit = el('button', { class: 'btn btn-primary', type: 'submit' }, '试算回复');
  const error = errorArea();
  const result = el('div', { class: 'stack', role: 'status' });
  const form = el('form', { class: 'form', autocomplete: 'off', onsubmit: calculate },
    el('p', { class: 'muted small' }, '根据所选房间的已发布规则试算。试算不播报，也不会调用外部模型。'),
    field('试算直播间', room), field('测试问题', text, '填写 1 至 400 字。'),
    error, el('div', { class: 'actions' }, submit), result);
  let request;
  showDialog('回复试算', form);
  const dialog = form.closest('dialog');
  const attached = () => dialog.open && form.isConnected && !signal.aborted;
  const observer = new MutationObserver(disposeIfDetached);
  observer.observe(form.parentNode, { childList: true });
  dialog.addEventListener('close', disposeIfDetached);
  signal.addEventListener('abort', disposeIfDetached, { once: true });
  room.addEventListener('change', reset);
  text.addEventListener('input', reset);

  function reset() {
    request?.abort();
    request = null;
    submit.disabled = false;
    error.hidden = true;
    result.replaceChildren();
  }

  function disposeIfDetached() {
    if (attached()) return;
    reset();
    observer.disconnect();
    dialog.removeEventListener('close', disposeIfDetached);
    signal.removeEventListener('abort', disposeIfDetached);
  }

  async function calculate(event) {
    event.preventDefault();
    if (request || !attached()) return;
    reset();
    const question = text.value.trim();
    if (!question || Array.from(question).length > 400) {
      error.textContent = '测试问题须为 1 至 400 字。';
      error.hidden = false;
      return;
    }
    const roomId = room.value;
    const controller = new AbortController();
    request = controller;
    const current = () => request === controller && attached();
    submit.disabled = true;
    result.textContent = '正在试算…';
    try {
      const { data } = await api(`/rooms/${encodeURIComponent(roomId)}/reply-preview`, {
        method: 'POST', body: { text: question }, signal: controller.signal,
      });
      if (current()) result.replaceChildren(...previewResult(data, roomId).filter(Boolean));
    } catch (failure) {
      if (current() && failure.name !== 'AbortError') {
        result.replaceChildren();
        error.textContent = previewError(failure);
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
