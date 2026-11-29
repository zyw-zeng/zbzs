import { el, button, field, options, heading, panel, table, facts, empty, notice, datetime, businessDay, validityDay, pill, query, showDialog, message } from './ui.js';

const incidentLabels = {
  source_disconnect: '评论源断连', comment_disconnect: '评论源断连', tts_failed: '语音合成失败', tts_timeout: '语音合成超时',
  device_offline: '终端失联', device_disconnect: '终端断连', usb_disconnect: 'USB 音频断开', usb_route_lost: 'USB 路由中断',
  authorization_revoked: '授权撤销', authorization_expired: '授权到期', playback_failed: '播放失败', session_interrupted: '场次中断',
  product_fact_changed: '播报中的商品资料已撤回或变更',
  model_reply_invalidated: '模型回复的授权或资料已变更',
  narration_changed: '播放中的讲解稿已撤回或变更', narration_audio_too_long: '讲解音频超过单句时长',
};
const counts = new Intl.NumberFormat('zh-CN');
const number = (value) => value == null ? '—' : counts.format(value);
const incidentName = (code) => incidentLabels[code] || code || '未知异常';
const decisionLabels = { speak: '准备回复', handoff: '转人工', ignore: '仅记录' };
const decisionReasons = {
  faq_match: '命中已发布常用回复', product_fact_match: '命中已发布商品资料',
  ambiguous_faq: '常用回复有多条匹配', ambiguous_fact: '商品资料有多条匹配', fact_expired: '商品资料已过期',
  no_match: '没有可用的答复依据', source_unverified: '评论来源或时间未核实', shadow_mode: '影子模式',
  queue_full: '播报队列已满', voice_unavailable: '音色不可用', comment_too_long: '评论过长，已记录',
  model_pending: '等待模型筛选', model_selected: '模型选中已审核资料', model_observed: '模型候选已记录',
  model_abstained: '模型选择转人工', model_timeout: '模型请求超时', model_unavailable: '模型服务不可用',
  model_invalid_result: '模型结果校验失败', model_forbidden: '模型使用受授权限制', model_sensitive_input: '敏感信息触发保护',
  model_rate_limited: '模型调用达到频率上限', model_evidence_changed: '候选资料已变化', model_cancelled: '模型任务已取消',
};

function decisionSection(decisions) {
  return el('section', { class: 'stack' }, el('h3', {}, '近期评论决策'),
    Array.isArray(decisions) && decisions.length ? table(['接收时间', '评论', '决策与原因', '引用依据'], decisions.map((row) => {
      const evidence = row.evidence;
      const label = evidence?.type === 'faq' ? '常用回复' : evidence?.type === 'product_fact' ? '商品资料' : null;
      return [datetime(row.received_at), el('div', { class: 'decision-text' }, row.text || '—'),
        el('div', { class: 'decision-text' }, decisionLabels[row.action] || '—',
          row.reason_code && el('div', { class: 'muted small' }, decisionReasons[row.reason_code] || row.reason_code)),
        label && el('div', { class: 'decision-text' }, `${label}${evidence.revision != null ? ` v${evidence.revision}` : ''}`,
          (evidence.product || evidence.topic) && el('div', { class: 'muted small' }, [evidence.product, evidence.topic].filter(Boolean).join(' · ')),
          evidence.selector === 'deepseek' && el('div', { class: 'muted small' }, 'DeepSeek 筛选'),
          evidence.id && el('div', { class: 'muted small' }, evidence.id)),
      ];
    })) : empty('本场暂无评论决策记录。'));
}

function metric(label, value) {
  return el('div', { class: 'surface metric' }, el('span', {}, label), el('strong', {}, number(value)));
}

function loadError(err, retry) {
  return el('div', { class: 'surface-body stack' }, notice(message(err), 'inline-error'), button('重试', retry, 'btn-small'));
}

function drawTrends(section, values) {
  if (!values.length) { section.replaceChildren(empty('当前范围内没有趋势数据。')); return; }
  const series = [['session_count', '助播场次'], ['reply_count', '已播答复'], ['incident_session_count', '异常场次']];
  const selector = el('select', { 'aria-label': '趋势指标' }, options(series, 'reply_count'));
  const figure = el('figure', { class: 'report-chart' });
  function draw() {
    const key = selector.value;
    const label = series.find(([value]) => value === key)[1];
    const max = Math.max(1, ...values.map((item) => Number(item[key]) || 0));
    const bars = el('div', { class: 'chart-bars', role: 'list', 'aria-label': label });
    values.forEach((item, index) => {
      const value = Number(item[key]) || 0;
      const endpoint = index === 0 || index === values.length - 1;
      const date = item.day?.slice(-5) || '—';
      const title = `${item.day} ${label} ${number(value)}`;
      const bar = el('span', { 'aria-hidden': 'true' });
      bar.style.setProperty('--bar-height', `${value / max * 100}%`);
      bars.append(el('div', { class: 'chart-column', role: 'listitem', title, 'aria-label': title }, bar,
        el('span', { 'aria-hidden': 'true' }, values.length <= 10 || endpoint ? date : '')));
    });
    figure.replaceChildren(bars);
  }
  selector.addEventListener('change', draw);
  section.replaceChildren(el('div', { class: 'surface-body stack' },
    el('div', { class: 'actions' }, field('趋势指标', selector)), figure));
  draw();
}

export async function renderReports(container, api, mode, { overview = false, userId = '' } = {}) {
  const admin = mode === 'admin';
  const prefix = admin ? '/admin/analytics' : '/reports';
  const range = el('select', { name: 'range_days' }, options([['7', '近 7 天'], ['30', '近 30 天']], 7));
  const scope = el('select', { name: admin ? 'user_id' : 'room_id', disabled: true }, options([['', '正在读取…']], ''));
  const refresh = button('刷新', () => load());
  const filters = el('div', { class: 'reports-filters' }, field('时间范围', range), field(admin ? '商户' : '直播间', scope), refresh);
  const filterWarning = el('p', { class: 'notice warning', role: 'status', hidden: true });
  const metrics = el('div', { class: 'metrics' });
  const sessionBody = el('div');
  const trendBody = el('div');
  const exceptionBody = el('div');
  const recentStatus = el('div');
  const windowNode = el('p', { class: 'muted small', role: 'status' });
  const sessions = panel(overview ? '最近助播' : '场次明细', '列出当前筛选范围内的会话。', sessionBody);
  const exceptions = panel('异常分类', '按异常事件次数汇总。', exceptionBody);
  const trends = panel('助播趋势', '按北京时间和场次开场日期统计。', trendBody);
  const current = panel('实时状态', '显示服务端最近的状态快照。', recentStatus);
  const title = overview ? '平台总览' : (admin ? '数据分析' : '数据统计');
  container.replaceChildren(heading(title, admin ? '查看账号使用和直播运行情况。' : '查看本工作区的助播记录和运行异常。', filters), filterWarning, metrics,
    overview ? el('div', { class: 'report-grid' }, sessions, current) : el('div', { class: 'report-grid' }, trends, exceptions),
    !overview && sessions, windowNode);

  let selectedUser = admin ? userId : '';
  let sequence = 0;
  let rows = [];

  function filtersForRequest() {
    return { range_days: range.value, [admin ? 'user_id' : 'room_id']: scope.disabled ? selectedUser : scope.value };
  }

  function drawSummary(data) {
    const indicators = admin
      ? [['活跃商户', data.active_users], ['助播场次', data.session_count], ['已播答复', data.reply_count], ['异常场次', data.incident_session_count]]
      : [['助播场次', data.session_count], ['已播答复', data.reply_count], ['异常场次', data.incident_session_count], ['异常次数', data.incident_count]];
    metrics.replaceChildren(...indicators.map(([label, value]) => metric(label, value)));
    recentStatus.replaceChildren(el('div', { class: 'surface-body' }, facts([
      ['正在助播', number(data.active_sessions)], ['在线设备', number(data.online_devices)], ['快照时间', datetime(data.as_of)],
    ])));
    if (data.window_start && data.window_end) windowNode.textContent = `统计日期 ${businessDay(data.window_start)} 至 ${validityDay(data.window_end)} · 北京时间`;
  }

  function drawSessions(data, generation, selection, append = false) {
    rows = append ? [...rows, ...data.items] : data.items;
    if (!rows.length) { sessionBody.replaceChildren(empty('当前范围内没有助播场次。')); return; }
    const columns = [...(admin ? ['商户'] : []), '直播间', '开场时间', '状态', '已播答复', '异常', '详情'];
    sessionBody.replaceChildren(table(columns, rows.map((item) => [
      ...(admin ? [item.workspace_name] : []), item.room_label, datetime(item.started_at), pill(item.status, item.status === 'active' ? '运行中' : null),
      number(item.reply_count), number(item.incident_count), el('button', { class: 'button-link', type: 'button', onclick: () => detail(item.id, item.room_label) }, '查看'),
    ])));
    if (data.next_cursor) {
      const next = button('加载更多', async () => {
        next.disabled = true;
        try {
          const { data: more } = await api(`${prefix}/sessions${query({ ...selection, cursor: data.next_cursor, limit: overview ? 5 : 20 })}`);
          if (generation === sequence) drawSessions(more, generation, selection, true);
        } catch (error) {
          if (generation === sequence && error.name !== 'AbortError') {
            next.remove();
            footer.append(loadError(error, () => load()));
          }
        } finally { next.disabled = false; }
      }, 'btn-small');
      const footer = el('div', { class: 'pager' }, next);
      sessionBody.append(footer);
    }
  }

  async function detail(id, roomName) {
    const detailView = el('div', { class: 'stack' }, empty('正在读取场次…'));
    showDialog(roomName || '场次详情', detailView);
    try {
      const { data } = await api(`${prefix}/sessions/${encodeURIComponent(id)}`);
      if (!detailView.isConnected) return;
      const incidents = data.incidents || [];
      detailView.replaceChildren(facts([
        ...(admin ? [['商户', data.workspace_name]] : []), ['直播间', data.room_label], ['开场时间', datetime(data.started_at)],
        ['结束时间', datetime(data.ended_at)], ['状态', pill(data.status, data.status === 'active' ? '运行中' : null)], ['已播答复', number(data.reply_count)],
        ...(data.narration_count != null ? [['已播讲解', number(data.narration_count)]] : []),
        ['异常次数', number(data.incident_count)], ['终端', data.device_id], ['平台场次', data.platform_session_id],
      ]), el('h3', {}, '运行异常'), incidents.length ? table(['异常类型', '发生时间'], incidents.map((event) => [incidentName(event.code), datetime(event.occurred_at)])) : empty('本场暂无异常记录。'),
      ...(!admin ? [decisionSection(data.comment_decisions)] : []));
    } catch (error) {
      if (detailView.isConnected && error.name !== 'AbortError') detailView.replaceChildren(loadError(error, () => detail(id, roomName)));
    }
  }

  async function load() {
    const generation = ++sequence;
    const selection = filtersForRequest();
    const params = query(selection);
    refresh.disabled = true;
    [metrics, sessionBody, trendBody, exceptionBody, recentStatus].forEach((section) => section.replaceChildren(empty('正在读取…')));
    windowNode.textContent = '';
    function fetchSection(path, section, draw) {
      return api(`${prefix}${path}`).then(({ data }) => {
        if (generation === sequence) draw(data);
      }).catch((error) => {
        if (generation === sequence && error.name !== 'AbortError') section.replaceChildren(loadError(error, load));
      });
    }
    const requests = [fetchSection(`/summary${params}`, metrics, drawSummary),
      fetchSection(`/sessions${query({ ...selection, limit: overview ? 5 : 20 })}`, sessionBody, (data) => drawSessions(data, generation, selection))];
    if (!overview) requests.push(fetchSection(`/trends${params}`, trendBody, (data) => drawTrends(trendBody, data.items || [])),
      fetchSection(`/exceptions${params}`, exceptionBody, (data) => exceptionBody.replaceChildren(data.items?.length
        ? table(['异常类型', '发生次数'], data.items.map((item) => [incidentName(item.code), number(item.count)]))
        : empty('当前范围内没有异常记录。'))));
    await Promise.all(requests);
    if (generation === sequence) refresh.disabled = false;
  }

  async function loadFilter() {
    try {
      const { data } = await api(admin ? '/admin/users?limit=100' : '/rooms');
      const choices = (data.items || []).map((item) => [item.id, admin ? item.workspace_name || item.username : item.label || item.room_key]);
      if (selectedUser && !choices.some(([value]) => value === selectedUser)) choices.push([selectedUser, '当前所选商户']);
      scope.replaceChildren(...options([['', admin ? '全部商户' : '全部直播间'], ...choices], selectedUser));
      scope.disabled = false;
    } catch (error) {
      if (error.name === 'AbortError') return;
      scope.replaceChildren(...options([['', admin ? '全部商户' : '全部直播间']], ''));
      filterWarning.textContent = '暂时无法读取筛选选项。可以刷新页面后重试。';
      filterWarning.hidden = false;
    }
  }

  range.addEventListener('change', load);
  scope.addEventListener('change', () => { selectedUser = scope.value; load(); });
  await Promise.all([loadFilter(), load()]);
}
