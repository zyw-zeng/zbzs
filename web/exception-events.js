import { sessionSourceLabel } from './diagnostic-sessions.js';
import { reportMerchant } from './report-merchant.js';
import { button, el, empty, errorArea, message, panel, query, table } from './ui.js';

export function exceptionEventsPanel(api, { admin, prefix, signal, showDetail, formatTime }) {
  const id = 'report-exception-events';
  const description = el('p', { class: 'muted small' });
  const feedback = errorArea();
  const listing = el('div');
  const closeButton = button('关闭异常明细', () => close(true), 'btn-small');
  const element = panel('异常明细', '', el('div', { class: 'surface-body stack' }, description, feedback, listing), closeButton);
  const heading = element.querySelector('h2');
  heading.id = `${id}-title`;
  heading.tabIndex = -1;
  element.id = id;
  element.hidden = true;
  element.setAttribute('aria-labelledby', heading.id);
  let selection;
  let request;
  let rows = [];
  let moreButton;

  const isOpen = () => Boolean(selection && element.isConnected && !signal.aborted);

  function close(restoreFocus = false) {
    if (!selection) return;
    const { trigger } = selection;
    selection = null;
    request?.abort();
    request = moreButton = null;
    rows = [];
    listing.removeAttribute('aria-busy');
    listing.replaceChildren();
    feedback.hidden = element.hidden = true;
    trigger.setAttribute('aria-expanded', 'false');
    if (restoreFocus && trigger.isConnected) trigger.focus();
  }

  function open(options) {
    const same = selection?.trigger === options.trigger;
    close(same);
    if (same || signal.aborted) return;
    selection = options;
    selection.trigger.setAttribute('aria-expanded', 'true');
    heading.textContent = `异常明细 · ${selection.label}`;
    description.replaceChildren(`${selection.total} 次 · 报表快照 `,
      el('time', { datetime: selection.asOf }, formatTime(selection.asOf)), ' · 北京时间');
    element.hidden = false;
    heading.focus();
    load();
  }

  function draw(data, older) {
    const previousCount = rows.length;
    const restoreFocus = older && moreButton === document.activeElement;
    rows = older ? [...rows, ...data.items] : data.items;
    moreButton = null;
    if (!rows.length) {
      listing.replaceChildren(empty('此报表快照没有对应的异常记录。'));
      return;
    }
    const columns = ['发生时间', ...(admin ? ['商户'] : []), '直播间', '评论来源', '场次'];
    listing.replaceChildren(table(columns, rows.map((item) => [
      el('time', { datetime: item.occurred_at }, formatTime(item.occurred_at) || '—'),
      ...(admin ? [reportMerchant(item)] : []), item.room_label, sessionSourceLabel(item.source),
      el('button', { type: 'button', class: 'button-link', 'aria-label': `查看场次 ${item.room_label || ''}`.trim(),
        onclick: () => showDetail(item) }, '查看场次'),
    ])));
    if (data.next_cursor) {
      moreButton = button('加载更多异常', () => load(data.next_cursor), 'btn-small');
      listing.append(el('div', { class: 'pager' }, moreButton));
    }
    if (restoreFocus) (listing.querySelectorAll('tbody button')[previousCount] || heading).focus();
  }

  async function load(cursor) {
    if (!isOpen() || request) return;
    const { filters, code, snapshot, asOf, windowStart, windowEnd } = selection;
    const controller = new AbortController();
    request = controller;
    const current = () => request === controller && isOpen();
    feedback.hidden = true;
    listing.setAttribute('aria-busy', 'true');
    if (moreButton) moreButton.disabled = true;
    if (!cursor) listing.replaceChildren(empty('正在读取异常明细…'));
    try {
      const { data } = await api(`${prefix}/exception-events${query({ ...filters, code, snapshot, cursor, limit: 20 })}`,
        { signal: controller.signal });
      if (!current()) return;
      if (data?.as_of !== asOf || data.window_start !== windowStart || data.window_end !== windowEnd || data.code !== code
        || !Array.isArray(data.items) || data.items.some((item) => item?.code !== code || !item.session_id)) {
        throw new Error('返回的明细与本次报表快照不一致，请刷新报表后重新查看。');
      }
      draw(data, Boolean(cursor));
    } catch (error) {
      if (current() && error.name !== 'AbortError') {
        feedback.textContent = message(error);
        feedback.hidden = false;
        if (!rows.length) listing.replaceChildren(el('div', { class: 'pager' }, button('重试读取明细', () => load(), 'btn-small')));
      }
    } finally {
      if (request === controller) {
        request = null;
        listing.removeAttribute('aria-busy');
        if (moreButton) moreButton.disabled = false;
      }
    }
  }

  signal.addEventListener('abort', () => close(), { once: true });
  return { element, id, open, close, isOpen };
}
