import { idempotencyKey } from './api.js';
import { button, closeDialog, el, empty, errorArea, field, message, notice, panel, pill, query, run, showDialog, table } from './ui.js';

function voiceText(input, label) {
  const value = input.value.trim();
  if (!value || Array.from(value).length > 100 || /[\p{C}\p{Z}]/u.test(value.replaceAll(' ', ''))) {
    throw new Error(`${label}须填写 1 至 100 个可打印字符。`);
  }
  return value;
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
  const element = panel('商户音色', '录入已获准的 MiniMax 音色，默认音色由商户选择。',
    el('div', {}, feedbackArea, listing, errorAreaNode, footer), el('div', { class: 'actions' }, refresh, create));
  let sequence = 0;
  let nextCursor;
  let failedCursor;

  function draw() {
    listing.replaceChildren(rows.size ? table(['显示名称', 'MiniMax 音色 ID', '状态'], Array.from(rows.values(), (item) => [
      el('div', {}, item.label, item.is_default && el('div', { class: 'muted small' }, '默认音色')),
      el('code', { class: 'decision-text' }, item.provider_voice_id),
      item.enabled ? pill('active', '已启用') : pill('disabled', '已停用'),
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

  function openEditor() {
    if (!element.isConnected) return;
    const provider = el('input', { name: 'provider_voice_id', required: true, autocomplete: 'off', spellcheck: 'false' });
    const label = el('input', { name: 'label', required: true });
    const submit = el('button', { type: 'submit', class: 'btn btn-primary' }, '确认录入');
    const formError = errorArea();
    const form = el('form', { class: 'form' }, notice('请填写 MiniMax 控制台中已获准用于该商户的音色 ID。'),
      field('MiniMax 音色 ID', provider), field('显示名称', label), formError, submit);
    const writeKeys = new Map();
    form.addEventListener('submit', (event) => {
      event.preventDefault();
      run(submit, formError, async () => {
        const body = { provider_voice_id: voiceText(provider, 'MiniMax 音色 ID'), label: voiceText(label, '显示名称') };
        const fingerprint = JSON.stringify(body);
        if (!writeKeys.has(fingerprint)) writeKeys.set(fingerprint, idempotencyKey());
        let item;
        try {
          ({ data: item } = await api(path, { method: 'POST', body, headers: { 'Idempotency-Key': writeKeys.get(fingerprint) } }));
        } catch (failure) {
          if (failure.code === 'idempotency_conflict') writeKeys.delete(fingerprint);
          if (failure.code === 'voice_profile_already_exists') throw new Error('该商户已录入此 MiniMax 音色 ID，请核对后重试。');
          throw failure;
        }
        if (!element.isConnected) return;
        if (form.closest('dialog')?.open) closeDialog();
        rows.set(item.id, item);
        draw();
        savedNotice.textContent = `已录入「${item.label}」。商户可在直播配置中选择。`;
        feedbackArea.hidden = false;
        await Promise.all([load(undefined, item), refreshAudit()]);
      });
    });
    showDialog('录入音色', form);
  }

  return { element, load };
}
