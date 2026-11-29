import { el, button, table, empty, errorArea, pill, datetime, message, query } from './ui.js';
import { sessionStatusReason } from './session-status-reason.js';
import { reportMerchant } from './report-merchant.js';

const modeLabels = { shadow: '影子观察', attended: '值守助播' };
const sourceLabels = { douyinlive: '抖音评论源', fixture: '本地联调（模拟）' };
const counts = new Intl.NumberFormat('zh-CN');

export function sessionModeLabel(mode) { return Object.hasOwn(modeLabels, mode) ? modeLabels[mode] : '未知模式'; }
export function sessionSourceLabel(source) { return Object.hasOwn(sourceLabels, source) ? sourceLabels[source] : '未知来源'; }

export function diagnosticSessionsPanel(api, { admin, getFilters, showDetail, signal }) {
  const prefix = admin ? '/admin/analytics' : '/reports';
  const listing = el('div');
  const feedback = errorArea();
  const refresh = button('刷新记录', () => load(), 'btn-small');
  const timestamp = el('p', { class: 'muted small', hidden: true });
  const panel = el('details', { class: 'surface pipeline-trace' }, el('summary', {}, '观察与未开场记录'),
    el('div', { class: 'pipeline-trace-body stack' }, el('p', { class: 'muted small' }, '按创建日期查询影子观察和未开场记录。'),
      refresh, feedback, listing, timestamp));
  let rows = [];
  let asOf = null;
  let moreButton = null;
  let request = null;

  const open = () => panel.open && panel.isConnected && !signal.aborted;

  function cancel() {
    request?.abort();
    request = null;
    listing.removeAttribute('aria-busy');
    refresh.disabled = false;
    if (moreButton) moreButton.disabled = false;
  }

  function filterChanged() {
    cancel();
    rows = [];
    asOf = moreButton = null;
    feedback.hidden = timestamp.hidden = true;
    listing.replaceChildren();
    if (open()) load();
  }

  function draw(data, cursor) {
    rows = cursor ? [...rows, ...data.items] : data.items;
    asOf = data.as_of;
    moreButton = null;
    if (rows.length) {
      const columns = [...(admin ? ['商户'] : []), '直播间', '模式与来源', '创建时间', '状态', '评论数', '最近评论', '详情'];
      listing.replaceChildren(table(columns, rows.map((item) => {
        const reason = sessionStatusReason(item);
        return [
          ...(admin ? [reportMerchant(item)] : []), item.room_label,
          el('div', {}, sessionModeLabel(item.mode), el('div', { class: 'muted small' }, sessionSourceLabel(item.source))), datetime(item.created_at),
          el('div', {}, pill(item.status, item.status === 'active' ? '运行中' : null),
            reason && el('div', { class: 'muted small' }, `${reason[0]} ${reason[1]}`)),
          Number.isInteger(item.comment_count) && item.comment_count >= 0 ? counts.format(item.comment_count) : '—', datetime(item.last_comment_at),
          el('button', { class: 'button-link', type: 'button', 'aria-label': `查看 ${item.room_label || '场次'}`, onclick: () => showDetail(item) }, '查看'),
        ];
      })));
      if (data.next_cursor) {
        moreButton = button('加载更多记录', () => load(data.next_cursor), 'btn-small');
        listing.append(el('div', { class: 'pager' }, moreButton));
      }
    } else listing.replaceChildren(empty('当前范围内暂无观察或未开场记录。'));
    timestamp.replaceChildren('记录快照 ', el('time', { datetime: asOf }, datetime(asOf)), ' · 北京时间');
    timestamp.hidden = false;
  }

  async function load(cursor) {
    if (!open() || request) return;
    const filters = getFilters();
    const scope = query(filters);
    const controller = new AbortController();
    request = controller;
    const current = () => request === controller && open() && query(getFilters()) === scope;
    refresh.disabled = true;
    if (moreButton) moreButton.disabled = true;
    feedback.hidden = true;
    listing.setAttribute('aria-busy', 'true');
    if (!rows.length) listing.replaceChildren(empty('正在读取观察与未开场记录…'));
    try {
      const { data } = await api(`${prefix}/diagnostic-sessions${query({ ...filters, cursor, limit: 20 })}`, { signal: controller.signal });
      if (!current()) return;
      if (!data?.as_of || !Array.isArray(data.items)) throw new Error('观察记录返回的数据不完整。');
      if (cursor && data.as_of !== asOf) throw new Error('记录快照已经变化，请刷新后继续。');
      draw(data, cursor);
    } catch (error) {
      if (current() && error.name !== 'AbortError') {
        if (!rows.length) listing.replaceChildren();
        feedback.textContent = rows.length ? `仍显示上次读取的记录。${message(error)}` : message(error);
        feedback.hidden = false;
      }
    } finally {
      if (request === controller) {
        request = null;
        listing.removeAttribute('aria-busy');
        refresh.disabled = false;
        if (moreButton) moreButton.disabled = false;
      }
    }
  }

  panel.addEventListener('toggle', filterChanged, { signal });
  signal.addEventListener('abort', cancel, { once: true });
  return { element: panel, filterChanged };
}
