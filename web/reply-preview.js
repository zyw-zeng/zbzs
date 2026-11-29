import { button, datetime, el, errorArea, facts, field, options, showDialog } from './ui.js';
import { protectedCommentReasons } from './protected-comments.js';

const ruleReasons = {
  faq_match: '命中已发布常用回复', product_fact_match: '命中已发布商品资料',
  ambiguous_faq: '有多条常用回复匹配', ambiguous_fact: '商品资料匹配有歧义',
  fact_expired: '匹配的商品资料已到期', no_match: '未找到可用的已审答复',
  ...protectedCommentReasons,
};
const sourceTypes = { faq: '常用回复', product_fact: '商品资料' };
const modelModes = { off: '关闭', observe: '观察（仅记录候选）', assist: '辅助（可采用已审资料）' };
const modelStatuses = {
  not_applicable: '该规则结果无需进入候选筛选', disabled: '模型辅助已关闭',
  forbidden: '房间未获准使用外部模型', model_sensitive_input: '输入未通过模型文本检查',
  no_candidate: '当前没有可用的已发布候选主题', eligible: '找到可供筛选的已发布候选主题',
};

function decisionDetails({ rule, model }) {
  const protectedComment = Object.hasOwn(protectedCommentReasons, rule?.reason_code);
  if (!['speak', 'handoff'].includes(rule?.action) || !Object.hasOwn(ruleReasons, rule.reason_code)
    || !Object.hasOwn(modelModes, model?.mode) || !Object.hasOwn(modelStatuses, model?.status)
    || (protectedComment && (rule.action !== 'handoff' || rule.answer !== null || rule.evidence !== null || model.status !== 'not_applicable'))) {
    throw new Error('Invalid reply preview result');
  }
  const evidence = rule.evidence;
  const basis = evidence && Object.hasOwn(sourceTypes, evidence.type)
    ? [sourceTypes[evidence.type], Number.isInteger(evidence.revision) && `v${evidence.revision}`, evidence.product, evidence.topic]
      .filter(Boolean).join(' · ')
    : null;
  const answer = rule.action === 'speak' && typeof rule.answer === 'string' && rule.answer;
  const topics = model.status === 'eligible' && Array.isArray(model.candidate_topics)
    ? model.candidate_topics.filter((topic) => typeof topic === 'string').slice(0, 8) : [];
  return [
    facts([['规则结果', rule.action === 'speak' ? '匹配已审答复' : '转人工'],
      ['判断依据', ruleReasons[rule.reason_code]], ...(basis ? [['引用版本', basis]] : []),
      ...(rule.expires_at ? [['答复有效期（北京时间）', datetime(rule.expires_at)]] : [])]),
    protectedComment && el('p', { class: 'muted small' }, '这类评论转人工处理，不进入漏答复盘。'),
    answer && literalText('已审答复', answer),
    el('strong', {}, '本地模型候选'),
    facts([['已保存的模型模式', modelModes[model.mode]], ['候选判断', modelStatuses[model.status]]]),
    topics.length > 0 && el('ul', {}, topics.map((topic) => el('li', {}, topic))),
  ];
}

function literalText(label, value) {
  return el('div', { class: 'stack' }, el('strong', {}, label),
    el('p', { class: 'notice', style: 'white-space: pre-wrap; overflow-wrap: anywhere' }, value));
}

function previewSnapshot(data) {
  const mode = data.allow_playback === true ? '可值守播报' : data.allow_playback === false ? '仅影子观察' : '播报权限未确认';
  return facts([['房间授权', mode], ['试算时间（北京时间）', datetime(data.as_of)]]);
}

function previewResult(data, roomId) {
  if (data?.room_id !== roomId) throw new Error('Invalid reply preview scope');
  return [el('h3', {}, '试算结果'), previewSnapshot(data), ...decisionDetails(data)];
}

function previewError(error, label = '回复试算') {
  if (error.status === 403) return '该直播间当前没有有效授权，请刷新房间授权后重试。';
  if (error.status === 404 && error.code === 'resource_not_found') return '该直播间已不可用，请刷新房间授权后重试。';
  if ([404, 405].includes(error.status)) return `当前服务版本暂未提供${label}，请联系管理员。`;
  if (error.name === 'TypeError') return '网络连接异常，请重试。';
  return `暂未能确认${label === '回复试算' ? '试算' : label}结果，请重试。`;
}

function roomPicker(rooms, preferredRoom) {
  const choices = rooms.filter((room) => room.authorized).map((room) => [room.id, room.label || room.room_key]);
  if (!choices.length) return null;
  const chosen = choices.some(([id]) => id === preferredRoom) ? preferredRoom : '';
  return el('select', { name: 'room_id', required: true },
    options([['', '请选择直播间', true], ...choices], chosen));
}

function mountPreview(title, form, signal, onDismiss) {
  showDialog(title, form);
  const dialog = form.closest('dialog');
  const attached = () => dialog.open && form.isConnected && !signal.aborted;
  const observer = new MutationObserver(disposeIfDetached);
  observer.observe(form.parentNode, { childList: true });
  dialog.addEventListener('close', disposeIfDetached);
  signal.addEventListener('abort', disposeIfDetached, { once: true });
  return attached;

  function disposeIfDetached() {
    if (attached()) return;
    onDismiss();
    observer.disconnect();
    dialog.removeEventListener('close', disposeIfDetached);
    signal.removeEventListener('abort', disposeIfDetached);
  }
}

export function showReplyPreview(api, rooms, preferredRoom, signal) {
  const room = roomPicker(rooms, preferredRoom);
  if (!room || signal.aborted) return;
  const text = el('textarea', { name: 'text', rows: 3, required: true, autocomplete: 'off' });
  const submit = el('button', { class: 'btn btn-primary', type: 'submit' }, '试算回复');
  const error = errorArea();
  const result = el('div', { class: 'stack', role: 'status' });
  const form = el('form', { class: 'form', autocomplete: 'off', onsubmit: calculate },
    el('p', { class: 'muted small' }, '根据所选房间的已发布规则试算。试算不播报，也不会调用外部模型。'),
    field('试算直播间', room), field('测试问题', text, '填写 1 至 400 字。'),
    error, el('div', { class: 'actions' }, submit), result);
  let request;
  const attached = mountPreview('回复试算', form, signal, reset);
  room.addEventListener('change', reset);
  text.addEventListener('input', reset);

  function reset() {
    request?.abort();
    request = null;
    submit.disabled = false;
    error.hidden = true;
    result.replaceChildren();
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

const caseKinds = { answer: '已审答复', handoff: '规则转人工', candidate: '候选主题' };
const caseLimit = 20;
const caseFileLimit = 128 * 1024;
const caseFileName = '回复试算用例.json';
const invalidCaseCharacters = /[\0\uD800-\uDFFF]/u;

function checkedCases(data) {
  if (!data || Object.keys(data).length !== 1 || !Array.isArray(data.cases)
      || !data.cases.length || data.cases.length > caseLimit) {
    throw new Error('用例须包含 1 至 20 道问题。');
  }
  return data.cases.map((entry, i) => {
    const label = `第 ${i + 1} 题`;
    const question = typeof entry?.text === 'string' ? entry.text.trim() : '';
    if (!question || invalidCaseCharacters.test(question) || Array.from(question).length > 400) {
      throw new Error(`${label}的问题须为 1 至 400 字，且不能包含无效字符。`);
    }
    const expected = entry.expect;
    if (Object.keys(entry).length !== 2 || !expected || !Object.hasOwn(caseKinds, expected.kind)) {
      throw new Error(`${label}的预期类型无效。`);
    }
    const { kind, value } = expected;
    if (kind === 'handoff') {
      if (Object.keys(expected).length !== 1) throw new Error(`${label}的规则转人工用例无需预期文本。`);
      return { text: question, expect: { kind } };
    }
    const limit = kind === 'answer' ? 1000 : 80;
    if (Object.keys(expected).length !== 2 || typeof value !== 'string' || !value.trim()
        || invalidCaseCharacters.test(value) || Array.from(value).length > limit) {
      throw new Error(`${label}的预期${caseKinds[kind]}须为 1 至 ${limit} 字，且不能包含无效字符。`);
    }
    return { text: question, expect: { kind, value } };
  });
}

function evaluationResult(data, roomId, cases) {
  const { results, summary } = data || {};
  if (data?.room_id !== roomId || !Array.isArray(results) || results.length !== cases.length
      || !summary || summary.total !== cases.length
      || !results.every((item, i) => item?.index === i + 1 && typeof item.passed === 'boolean')
      || summary.passed !== results.filter((item) => item.passed).length) {
    throw new Error('Invalid reply evaluation result');
  }
  const byKind = Object.entries(caseKinds).flatMap(([kind, label]) => {
    const total = cases.filter((entry) => entry.expect.kind === kind).length;
    const passed = results.filter((item, i) => cases[i].expect.kind === kind && item.passed).length;
    if (summary.by_kind?.[kind]?.total !== total || summary.by_kind?.[kind]?.passed !== passed) {
      throw new Error('Invalid reply evaluation totals');
    }
    return total ? [[label, `${passed} / ${total} 题通过`]] : [];
  });
  return [
    el('h3', {}, `通过 ${summary.passed} / ${summary.total} 题`), previewSnapshot(data),
    facts(byKind),
    results.map((actual, i) => {
      const expected = cases[i].expect;
      return el('details', { class: 'pipeline-trace', open: !actual.passed },
        el('summary', {}, `第 ${actual.index} 题 · ${actual.passed ? '通过' : '未通过'} · ${caseKinds[expected.kind]}`),
        el('div', { class: 'pipeline-trace-body stack' },
          expected.kind !== 'handoff' && literalText(`预期${caseKinds[expected.kind]}`, expected.value),
          decisionDetails(actual)));
    }),
  ];
}

export function showReplyEvaluation(api, rooms, preferredRoom, signal) {
  const room = roomPicker(rooms, preferredRoom);
  if (!room || signal.aborted) return;
  const rows = [];
  const entries = el('div', { class: 'stack' });
  const result = el('div', { class: 'stack' });
  const status = el('p', { class: 'muted small', role: 'status' });
  const error = errorArea();
  const add = button('添加问题', () => appendCase().text.focus(), 'btn-small');
  const upload = el('input', { type: 'file', accept: '.json,application/json', hidden: true, onchange: importCases });
  const importButton = button('导入用例', () => upload.click(), 'btn-small');
  const submit = el('button', { class: 'btn btn-primary', type: 'submit' }, '开始批量试算');
  const form = el('form', { class: 'form', autocomplete: 'off', onsubmit: calculate },
    el('p', { class: 'muted small' }, '在同一授权房间对照 1 至 20 个测试问题。仅使用已发布规则与本地候选，试算不播报。'),
    field('试算直播间', room),
    el('div', { class: 'actions' }, importButton, upload, button('导出用例', exportCases, 'btn-small')),
    entries, el('div', { class: 'actions' }, add), error,
    el('div', { class: 'actions' }, submit), status, result);
  let request;
  let importRevision = 0;
  const attached = mountPreview('批量试算', form, signal, clearResult);
  room.addEventListener('change', clearResult);
  entries.addEventListener('input', changed);
  appendCase();

  function clearResult() {
    importRevision += 1;
    request?.abort();
    request = null;
    submit.disabled = false;
    status.textContent = '';
    error.hidden = true;
    result.replaceChildren();
  }

  function changed() {
    clearResult();
    importButton.textContent = rows.some(({ text, answer, topic }) => text.value || answer.value || topic.value)
      ? '导入并替换用例' : '导入用例';
  }

  function refreshLabels() {
    add.disabled = rows.length >= caseLimit;
    rows.forEach(({ legend, remove }, i) => {
      legend.textContent = `第 ${i + 1} 题`;
      remove.disabled = rows.length === 1;
      remove.setAttribute('aria-label', `移除第 ${i + 1} 题`);
    });
  }

  function appendCase(entry) {
    const expected = entry?.expect;
    const text = el('textarea', { name: 'text', rows: 2 }, entry?.text || '');
    const kind = el('select', { name: 'kind' }, options(Object.entries(caseKinds), expected?.kind || 'answer'));
    const answer = el('textarea', { name: 'answer', rows: 2 }, expected?.kind === 'answer' ? expected.value : '');
    const topic = el('textarea', { name: 'topic', rows: 1 }, expected?.kind === 'candidate' ? expected.value : '');
    const answerField = field('预期答复', answer, '与已审答复逐字对照，含空格与换行。');
    const topicField = field('预期候选主题', topic, '输入一个完整主题名称。');
    const handoffHint = el('p', { class: 'muted small' }, '规则判为转人工即可通过，即使有本地候选。');
    const legend = el('legend');
    const remove = button('移除问题', () => {
      const index = rows.indexOf(row);
      rows.splice(index, 1);
      fieldset.remove();
      refreshLabels();
      changed();
      rows[Math.min(index, rows.length - 1)].text.focus();
    }, 'btn-small');
    const fieldset = el('fieldset', { class: 'surface surface-body form', style: 'min-inline-size: 0' }, legend,
      field('测试问题', text), field('预期类型', kind), answerField, topicField, handoffHint, el('div', { class: 'actions' }, remove));
    const row = { text, kind, answer, topic, legend, remove };
    const updateKind = () => {
      answer.disabled = answerField.hidden = kind.value !== 'answer';
      topic.disabled = topicField.hidden = kind.value !== 'candidate';
      handoffHint.hidden = kind.value !== 'handoff';
    };
    kind.addEventListener('change', () => { updateKind(); changed(); });
    updateKind();
    rows.push(row);
    entries.append(fieldset);
    refreshLabels();
    changed();
    return row;
  }

  function formCases() {
    return checkedCases({ cases: rows.map(({ text, kind, answer, topic }) => ({
      text: text.value,
      expect: kind.value === 'handoff' ? { kind: 'handoff' }
        : { kind: kind.value, value: kind.value === 'answer' ? answer.value : topic.value },
    })) });
  }

  function showError(message) {
    error.textContent = message;
    error.hidden = false;
  }

  async function importCases() {
    const file = upload.files[0];
    upload.value = '';
    if (!file) return;
    const version = ++importRevision;
    let data;
    if (file.size > caseFileLimit) { showError('用例文件不能超过 128 KiB。'); return; }
    try {
      data = JSON.parse(new TextDecoder('utf-8', { fatal: true }).decode(await file.arrayBuffer()));
    } catch {
      if (attached() && version === importRevision) showError('请选择有效的 UTF-8 JSON 用例文件。');
      return;
    }
    if (!attached() || version !== importRevision) return;
    let cases;
    try { cases = checkedCases(data); }
    catch (failure) { showError(failure.message); return; }
    entries.replaceChildren();
    rows.length = 0;
    for (const entry of cases) appendCase(entry);
    status.textContent = `已导入 ${cases.length} 题。`;
    rows[0].text.focus();
  }

  function exportCases() {
    let cases;
    try { cases = formCases(); }
    catch (failure) { showError(failure.message); return; }
    error.hidden = true;
    const json = new Blob([JSON.stringify({ cases }, null, 2)], { type: 'application/json;charset=utf-8' });
    if (json.size > caseFileLimit) { showError('用例文件超过 128 KiB，请减少问题数后导出。'); return; }
    const url = URL.createObjectURL(json);
    el('a', { href: url, download: caseFileName }).click();
    setTimeout(() => URL.revokeObjectURL(url), 0);
  }

  async function calculate(event) {
    event.preventDefault();
    if (request || !attached()) return;
    clearResult();
    let cases;
    try { cases = formCases(); }
    catch (failure) { showError(failure.message); return; }
    const roomId = room.value;
    const controller = new AbortController();
    request = controller;
    const current = () => request === controller && attached();
    submit.disabled = true;
    status.textContent = '正在批量试算…';
    try {
      const { data } = await api(`/rooms/${encodeURIComponent(roomId)}/reply-evaluation`, {
        method: 'POST', body: { cases }, signal: controller.signal,
      });
      if (current()) {
        result.replaceChildren(...evaluationResult(data, roomId, cases).flat(Infinity).filter(Boolean));
        status.textContent = `批量试算完成，${data.summary.passed} / ${data.summary.total} 题通过。`;
      }
    } catch (failure) {
      if (current() && failure.name !== 'AbortError') {
        status.textContent = '';
        showError(previewError(failure, '批量试算'));
      }
    } finally {
      if (request === controller) {
        request = null;
        submit.disabled = false;
      }
    }
  }
}
