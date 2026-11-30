import { idempotencyKey } from './api.js';
import { button, closeDialog, el, empty, errorArea, field, message, notice, panel, pill, query, run, showDialog, table } from './ui.js';

function voiceText(input, label) {
  const value = input.value.trim();
  if (!value || Array.from(value).length > 100 || /[\p{C}\p{Z}]/u.test(value.replaceAll(' ', ''))) {
    throw new Error(`${label}须填写 1 至 100 个可打印字符。`);
  }
  return value;
}

const providers = [['minimax', 'MiniMax'], ['aliyun_cosyvoice', '阿里云 CosyVoice']];

function providerLabel(value) {
  return providers.find(([id]) => id === value)?.[1] || value || '未标注供应商';
}

export function adminVoicesPanel(api, accountPath, refreshAudit) {
  const path = `${accountPath}/voice-profiles`;
  const rows = new Map();
  const listing = el('div');
  const savedNotice = notice('');
  const error = errorArea();
  const refresh = button('刷新音色', () => load(), 'btn-small');
  const create = button('录入音色', openEditor, 'btn-primary');
  const retry = button('重试读取音色', () => load(failedCursor), 'btn-small');
  const more = button('加载更多音色', () => load(nextCursor), 'btn-small');
  const feedbackArea = el('div', { class: 'surface-body', hidden: true }, savedNotice);
  const errorAreaNode = el('div', { class: 'surface-body stack', hidden: true }, error, retry);
  const footer = el('div', { class: 'pager', hidden: true }, more);
  const element = panel('商户音色', '录入已获准的 MiniMax 或阿里云 CosyVoice 音色，默认音色由商户选择。',
    el('div', {}, feedbackArea, listing, errorAreaNode, footer), el('div', { class: 'actions' }, refresh, create));
  let sequence = 0;
  let nextCursor;
  let failedCursor;

  function draw() {
    listing.replaceChildren(rows.size ? table(['显示名称', '供应商 / 模型', '音色 ID', '状态', '操作'], Array.from(rows.values(), (item) => [
      el('div', {}, item.label, item.is_default && el('div', { class: 'muted small' }, '默认音色')),
      el('div', {}, providerLabel(item.provider || 'minimax'), item.model && el('div', { class: 'muted small' }, item.model)),
      el('code', { class: 'decision-text' }, item.provider_voice_id),
      item.enabled ? pill('active', '已启用') : pill('disabled', '已停用'),
      item.etag ? button(item.enabled ? '停用音色' : '恢复音色', () => openStateEditor(item), item.enabled ? 'btn-small btn-danger' : 'btn-small') : null,
    ])) : empty('该商户暂无录入的音色。'));
    footer.hidden = !nextCursor;
  }

  async function load(cursor, recorded) {
    if (!element.isConnected) return;
    const current = ++sequence;
    refresh.disabled = more.disabled = retry.disabled = true;
    errorAreaNode.hidden = true;
    listing.setAttribute('aria-busy', 'true');
    if (!rows.size) listing.replaceChildren(empty('正在读取商户音色…'));
    try {
      const { data } = await api(`${path}${query({ limit: 30, cursor })}`);
      if (sequence !== current || !element.isConnected) return;
      if (!cursor) rows.clear();
      for (const item of data.items) rows.set(item.id, item);
      if (recorded && !rows.has(recorded.id)) rows.set(recorded.id, recorded);
      nextCursor = data.next_cursor;
      draw();
    } catch (failure) {
      if (sequence !== current || !element.isConnected || failure.name === 'AbortError') return;
      if (!rows.size) listing.replaceChildren();
      failedCursor = cursor;
      error.textContent = message(failure);
      error.hidden = errorAreaNode.hidden = false;
    } finally {
      if (sequence === current) {
        listing.removeAttribute('aria-busy');
        refresh.disabled = more.disabled = retry.disabled = false;
      }
    }
  }

  async function applyChange(item, form, text) {
    if (!element.isConnected) return;
    if (form.closest('dialog')?.open) closeDialog();
    rows.set(item.id, item);
    draw();
    savedNotice.textContent = text;
    feedbackArea.hidden = false;
    await Promise.all([load(undefined, item), refreshAudit()]);
  }

  function openEditor() {
    if (!element.isConnected) return;
    const providerKind = el('select', { name: 'provider' }, ...providers.map(([id, label]) => el('option', { value: id }, label)));
    const provider = el('input', { name: 'provider_voice_id', required: true, autocomplete: 'off', spellcheck: 'false' });
    const model = el('input', { name: 'model', maxlength: '80', autocomplete: 'off', spellcheck: 'false', placeholder: '例如 speech-2.8-turbo 或 cosyvoice-v1' });
    const label = el('input', { name: 'label', required: true });
    const submit = el('button', { type: 'submit', class: 'btn btn-primary' }, '确认录入');
    const formError = errorArea();
    const voiceIdLabel = el('span', {}, '供应商音色 ID');
    const form = el('form', { class: 'form' }, notice('录入前请确认该供应商音色已获准用于此商户。供应商凭据由服务端管理。'),
      field('供应商', providerKind), el('label', { class: 'field' }, voiceIdLabel, provider), field('模型（可选）', model),
      field('显示名称', label), formError, submit);
    providerKind.addEventListener('change', () => { voiceIdLabel.textContent = `${providerLabel(providerKind.value)} 音色 ID`; });
    const writeKeys = new Map();
    form.addEventListener('submit', (event) => {
      event.preventDefault();
      run(submit, formError, async () => {
        const body = { provider: providerKind.value, provider_voice_id: voiceText(provider, `${providerLabel(providerKind.value)} 音色 ID`),
          model: model.value.trim() || null, label: voiceText(label, '显示名称') };
        const fingerprint = JSON.stringify(body);
        if (!writeKeys.has(fingerprint)) writeKeys.set(fingerprint, idempotencyKey());
        let item;
        try {
          ({ data: item } = await api(path, { method: 'POST', body, headers: { 'Idempotency-Key': writeKeys.get(fingerprint) } }));
        } catch (failure) {
          if (failure.code === 'idempotency_conflict') writeKeys.delete(fingerprint);
          if (failure.code === 'voice_profile_already_exists') throw new Error('该商户已录入此供应商音色 ID，请核对后重试。');
          throw failure;
        }
        await applyChange(item, form, `已录入「${item.label}」。商户可在直播配置中选择。`);
      });
    });
    showDialog('录入音色', form);
  }

  function openStateEditor(initial) {
    if (!element.isConnected) return;
    let item = initial;
    const enabled = !item.enabled;
    const title = enabled ? '恢复音色' : '停用音色';
    const detail = notice('');
    const reason = el('textarea', { name: 'reason', rows: 3, required: true });
    const submit = el('button', { type: 'submit', class: `btn ${enabled ? 'btn-primary' : 'btn-danger'}` }, enabled ? '确认恢复' : '确认停用');
    const formError = errorArea();
    const form = el('form', { class: 'form' }, el('strong', {}, item.label), detail, field('操作原因', reason), formError,
      el('div', { class: 'actions' }, button('关闭', closeDialog), submit));
    const writeKeys = new Map();
    function describe() {
      detail.textContent = enabled
        ? '恢复后商户可选择此音色并保存为默认。已暂停的场次仍需在 Android 手动恢复。'
        : `停用后，使用此音色的值守场次将暂停。${item.is_default ? '此音色是当前默认，默认选择将清空。' : '若此音色已被设为默认，默认选择也会清空。'}`;
    }
    describe();
    form.addEventListener('submit', (event) => {
      event.preventDefault();
      if (item.enabled === enabled) return;
      run(submit, formError, async () => {
        const text = reason.value.trim();
        if (!text || Array.from(text).length > 250) throw new Error('操作原因须填写 1 至 250 个字符。');
        const body = { enabled, reason: text };
        const fingerprint = JSON.stringify([item.etag, body]);
        if (!writeKeys.has(fingerprint)) writeKeys.set(fingerprint, idempotencyKey());
        try {
          const { data } = await api(`${path}/${encodeURIComponent(item.id)}`, {
            method: 'PATCH', body, headers: { 'If-Match': item.etag, 'Idempotency-Key': writeKeys.get(fingerprint) },
          });
          await applyChange(data, form, enabled ? `已恢复「${data.label}」。` : `已停用「${data.label}」。`);
        } catch (failure) {
          if (failure.code === 'idempotency_conflict') writeKeys.delete(fingerprint);
          const current = failure.details?.current;
          if (failure.code !== 'voice_profile_version_conflict' || current?.id !== item.id || !current.etag) throw failure;
          if (!element.isConnected || !form.closest('dialog')?.open) return;
          item = current;
          rows.set(item.id, item);
          draw();
          describe();
          submit.hidden = item.enabled === enabled;
          throw new Error(submit.hidden ? '另一端已完成此操作，列表已更新。' : '音色状态已更新。操作原因已保留，请核对当前状态后再次确认。');
        }
      });
    });
    showDialog(title, form);
  }

  return { element, load };
}
