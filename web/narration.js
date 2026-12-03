import { idempotencyKey } from './api.js';
import { el, options, field, button, panel, empty, notice, errorArea, run, pill, query, showDialog, message } from './ui.js';

function linePill(line) {
  if (line.status === 'confirmed') return pill('confirmed', '已确认');
  return pill('', '待确认');
}

export function narrationPanel(api, getRooms, getDefaultRoom, onPublicationChange) {
  const productSelect = el('select', { 'aria-label': '选择商品' });
  const record = el('div');
  const action = button('生成 / 追加话术', () => openGenerate(), 'btn-small');
  let products = [];
  let productId = null;
  let lines = [];
  let sequence = 0;

  async function loadProducts(preferredId) {
    try {
      const { data } = await api(`/products${query({ limit: 100 })}`);
      products = data.items || [];
      const chosen = [preferredId, productId, products[0]?.id].find((id) => products.some((p) => p.id === id));
      productSelect.replaceChildren(...options(products.length ? products.map((p) => [p.id, p.product]) : [['', '暂无商品']], chosen ?? ''));
      productSelect.disabled = !products.length;
      if (chosen) productId = chosen;
      return chosen;
    } catch (error) {
      record.replaceChildren(notice(message(error), 'inline-error'), button('重试', () => loadProducts()));
      return null;
    }
  }

  async function loadLines() {
    const current = ++sequence;
    if (!productId) { record.replaceChildren(empty('选择商品后查看其讲解话术。')); action.disabled = true; return; }
    action.disabled = false;
    record.replaceChildren(empty('正在读取讲解话术…'));
    try {
      const { data } = await api(`/products/${encodeURIComponent(productId)}/narration`);
      if (current !== sequence) return;
      lines = data.items || [];
      if (!lines.length) {
        record.replaceChildren(empty('该商品尚未生成话术，点击「生成 / 追加话术」。'));
        return;
      }
      const confirmed = lines.filter((l) => l.status === 'confirmed').length;
      record.replaceChildren(
        el('div', { class: 'stack' },
          el('div', { class: 'surface-body' }, field('商品', productSelect), field('已确认进度', el('b', {}, `${confirmed} / ${lines.length} 条`))),
          el('ol', { class: 'narration-line-preview' },
            ...lines.map((line) => el('li', { class: `narration-line ${line.status}` },
              el('div', { class: 'narration-line-head' },
                el('span', { class: 'small muted' }, `#${line.position} · ${line.angle || '无角度'}`), linePill(line)),
              el('p', {}, line.text),
              el('div', { class: 'actions' },
                button('确认', () => confirmLine(line.id), 'btn-small'),
                button('重新生成', () => openRegenerate(line), 'btn-small'))))),
          el('div', { class: 'actions' },
            button('一键确认', () => confirmAll(), 'btn-small'),
            button('生成 / 追加话术', () => openGenerate(), 'btn-small')),
        ),
      );
    } catch (error) {
      if (current === sequence && error.name !== 'AbortError') record.replaceChildren(notice(message(error), 'inline-error'), button('重试', loadLines));
    }
  }

  async function confirmLine(lineId) {
    const feedback = notice('正在确认…');
    record.prepend(feedback);
    await run(action, feedback, async () => {
      await api(`/products/${encodeURIComponent(productId)}/narration/confirm`, {
        method: 'POST', body: { line_ids: [lineId] }, headers: { 'Idempotency-Key': idempotencyKey() },
      });
      await loadLines();
    });
  }

  async function confirmAll() {
    const feedback = notice('正在一键确认…');
    record.prepend(feedback);
    await run(action, feedback, async () => {
      await api(`/products/${encodeURIComponent(productId)}/narration/confirm`, {
        method: 'POST', body: { confirm_all: true }, headers: { 'Idempotency-Key': idempotencyKey() },
      });
      await loadLines();
    });
  }

  function openGenerate() {
    if (!productId) return;
    const view = el('div', { class: 'stack' },
      el('p', { class: 'muted' }, '指定本次要生成的话术条数（1~50）。追加会保留已确认的话术，只补充新条数。'),
      field('条数', el('input', { type: 'number', min: '1', max: '50', value: '15' })));
    const error = errorArea();
    const submit = el('button', { type: 'submit', class: 'btn btn-primary' }, '开始生成');
    const form = el('form', { class: 'form' }, view, error, el('div', { class: 'actions' }, submit));
    showDialog('生成话术', form);
    form.addEventListener('submit', (event) => {
      event.preventDefault();
      const count = Number(form.querySelector('input').value);
      if (!Number.isInteger(count) || count < 1 || count > 50) { error.textContent = '条数须为 1 至 50 的整数。'; error.hidden = false; return; }
      run(submit, error, async () => {
        const hasExisting = lines.length > 0;
        const path = hasExisting ? 'append' : 'generate';
        await api(`/products/${encodeURIComponent(productId)}/narration/${path}`, {
          method: 'POST', body: { count }, headers: { 'Idempotency-Key': idempotencyKey() },
        });
        showDialog.close?.();
        document.querySelector('#dialog-close')?.click();
        onPublicationChange?.(productId);
        await loadLines();
      });
    });
  }

  function openRegenerate(line) {
    const view = el('div', { class: 'stack' },
      el('p', { class: 'muted' }, `重新生成第 ${line.position} 条。可填写不满意点，让 AI 针对性改进。`),
      el('p', {}, line.text),
      field('不满意点（选填）', el('textarea', { rows: '2', placeholder: '如：太长、不够口语、别重复卖点…' })));
    const error = errorArea();
    const submit = el('button', { type: 'submit', class: 'btn btn-primary' }, '重新生成');
    const form = el('form', { class: 'form' }, view, error, el('div', { class: 'actions' }, submit));
    showDialog('重新生成话术', form);
    form.addEventListener('submit', (event) => {
      event.preventDefault();
      const feedback = form.querySelector('textarea').value.trim();
      run(submit, error, async () => {
        await api(`/narration-lines/${encodeURIComponent(line.id)}/regenerate`, {
          method: 'POST', body: { feedback: feedback || null }, headers: { 'Idempotency-Key': idempotencyKey() },
        });
        document.querySelector('#dialog-close')?.click();
        await loadLines();
      });
    });
  }

  productSelect.addEventListener('change', () => { productId = productSelect.value; loadLines(); });
  loadProducts();
  return { updateRooms: () => {}, load: () => loadProducts(), element: panel('讲解话术', '由已确认的商品知识库生成 1~50 条完整直播话术，逐条确认后用于现场讲解。',
    el('div', { class: 'stack' }, record), action) };
}
