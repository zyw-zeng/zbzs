import { el, button, field, options, heading, panel, table, facts, empty, notice, errorArea, datetime, businessDay, validityDay, pill, query, showDialog, message } from './ui.js';
import { readCursorPages, subscribeSse } from './api.js';
import { deviceStatusPanel } from './device-status.js';
import { diagnosticSessionsPanel, sessionModeLabel, sessionSourceLabel } from './diagnostic-sessions.js';
import { audioFocusReason, componentFaultReason, sessionStatusReason } from './session-status-reason.js';
import { listenerChecksPanel } from './listener-checks.js';
import { exceptionEventsPanel } from './exception-events.js';
import { commentReviewPanel } from './comment-review.js';
import { merchantDisplayName, reportMerchant } from './report-merchant.js';
import { protectedCommentReasons } from './protected-comments.js';

const sourceFaultLabels = {
  source_disconnected: '评论源断连', source_lease_expired: '评论源租约已过期', source_unavailable: '评论源不可用',
  source_offline: '抖音直播间已离线', source_ended: '抖音直播已结束', source_account_no_room: '抖音账号暂无直播间',
  source_not_found: '评论源找不到房间', source_unknown: '抖音直播状态待确认', platform_session_changed: '抖音直播场次已变化',
};

export function sourceFaultName(code) {
  return Object.hasOwn(sourceFaultLabels, code) ? sourceFaultLabels[code] : null;
}

const incidentLabels = {
  source_disconnect: '评论源断连', comment_disconnect: '评论源断连',
  tts_failed: '语音合成失败',
  tts_quota_exhausted: 'MiniMax 今日调用额度已用完', model_quota_exhausted: 'DeepSeek 今日调用额度已用完',
  model_quota_unavailable: '暂时无法核对 DeepSeek 调用额度',
  device_offline: '终端失联', device_disconnect: '终端断连', usb_disconnect: 'USB 音频断开', usb_route_lost: 'USB 路由中断',
  authorization_revoked: '授权撤销', authorization_expired: '授权到期', playback_failed: '播放失败', session_interrupted: '场次中断',
  installation_revoked: 'Android 设备已停用',
  password_changed: '商户已修改账号密码',
  faq_withdrawn: '播报中的常用回复已撤回',
  product_fact_changed: '播报中的商品资料已撤回或变更',
  model_reply_invalidated: '模型回复的授权或资料已变更',
  voice_disabled: '播报音色已停用',
  reply_policy_blocked: '评论保护规则已中止播报',
  narration_changed: '播放中的讲解稿已撤回或变更',
};
const counts = new Intl.NumberFormat('zh-CN');
const number = (value) => value == null ? '—' : counts.format(value);
const reportRefreshInterval = 60_000;
const reportReadDeadline = 15_000;
const maxDashboardPage = 100;
const latencyColumns = ['来源', '回复任务', '有效样本', '过期且无起播回执', 'P50（毫秒）', 'P95（毫秒）'];
const latencyDescription = '从服务端收到评论算到收到设备的开始送音回执。观众侧听音需独立核对。';
const commentOutcomeRows = [
  ['received', '已接收评论'], ['played', '已完成送音'], ['pending', '处理中'], ['unplayed', '任务未完成'],
  ['protected', '保护转人工'], ['unmatched', '无可用答复'], ['handoff', '其他转人工'], ['ignored', '仅记录及其他'],
];
const commentOutcomeEvidence = '已完成送音取自设备回执，观众侧听音另行登记。';
function incidentName(code) {
  const knownReason = sourceFaultName(code) || componentFaultReason(code);
  if (knownReason) return knownReason;
  if (Object.hasOwn(incidentLabels, code)) return incidentLabels[code];
  return typeof code === 'string' && /^[a-z][a-z0-9_]{0,63}$/.test(code) ? code : '其他运行异常';
}
const decisionLabels = { speak: '准备回复', handoff: '转人工', ignore: '仅记录' };
const decisionReasons = {
  ...protectedCommentReasons,
  faq_match: '命中已发布常用回复', product_fact_match: '命中已发布商品资料',
  ambiguous_faq: '常用回复有多条匹配', ambiguous_fact: '商品资料有多条匹配', fact_expired: '商品资料已过期',
  no_match: '没有可用的答复依据', source_unverified: '评论来源或时间未核实', shadow_mode: '影子模式',
  queue_full: '播报队列已满', voice_unavailable: '音色不可用', comment_too_long: '评论过长，已记录',
  duplicate_question: '8 秒内已有相同问题的播报任务，本条仅记录。',
  model_pending: '等待模型筛选', model_selected: '模型选中已审核资料', model_observed: '模型候选已记录',
  tts_quota_exhausted: 'MiniMax 今日调用额度已用完', model_quota_exhausted: 'DeepSeek 今日调用额度已用完',
  tts_quota_unavailable: '暂时无法核对 MiniMax 调用额度', model_quota_unavailable: '暂时无法核对 DeepSeek 调用额度',
  model_abstained: '模型选择转人工', model_timeout: '模型请求超时', model_unavailable: '模型服务不可用',
  model_invalid_result: '模型结果校验失败', model_forbidden: '模型使用受授权限制', model_sensitive_input: '敏感信息触发保护',
  model_rate_limited: '模型调用达到频率上限', model_evidence_changed: '候选资料已变化', model_cancelled: '模型任务已取消',
};

const traceStages = [
  ['source_at', '评论源事件时间'], ['received_at', '服务端接收评论'], ['queued_at', '任务入队'],
  ['generation_started_at', '开始合成'], ['audio_ready_at', '服务端音频就绪'], ['dispatched_at', '任务下发'],
  ['accepted_at', '设备接单回执'], ['playing_at', '设备起播回执'], ['completed_at', '设备完成回执'],
];
const traceStates = {
  queued: '排队中', generating: '合成中', ready: '音频就绪', dispatched: '已下发', accepted: '设备已接收',
  playing: '设备送音中', completed: '设备已完成送音', expired: '任务已过期', stopped: '任务已停止', failed: '任务失败',
};
const livePlaybackStages = {
  dispatched: '已下发，等待 Android 接收', accepted: 'Android 已接收，等待开始送音', playing: 'Android 正在送音',
};
const playbackKinds = { reply: '弹幕回复', narration: '直播讲解' };
const inactivePlayback = {
  ready: '场次尚未开始。', starting: '场次正在准备。', paused: '场次已暂停。', stopping: '场次正在停止。',
  ended: '场次已结束。', stopped: '场次已停止。', failed: '场次已失败。', interrupted: '场次已中断。',
};
const traceDecisions = { ...decisionLabels, queued: '允许入队', shadow: '影子观察', handoff: '转人工',
  model_pending: '等待模型筛选', duplicate_question: '重复问题，已跳过' };
const pipelineSourceStates = { connected: ['active', '已连接'], starting: ['starting', '连接中'], expired: ['expired', '租约过期'], inactive: ['', '未连接'], fixture: ['', '联调来源'] };
const pipelineDeviceStates = { online: ['active', '在线'], stale: ['expired', '心跳过期'], missing: ['', '暂无上报'],
  revoked: ['disabled', '设备已停用'] };
const preciseTimeOptions = { timeZone: 'Asia/Shanghai', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23' };
const preciseSeconds = new Intl.DateTimeFormat('zh-CN', preciseTimeOptions);
const preciseMilliseconds = new Intl.DateTimeFormat('zh-CN', { ...preciseTimeOptions, fractionalSecondDigits: 3 });

function pipelineTime(value) {
  if (!value) return null;
  const date = new Date(value);
  if (!Number.isFinite(date.valueOf())) return null;
  return (/T\d{2}:\d{2}:\d{2}\.\d+/.test(value) ? preciseMilliseconds : preciseSeconds).format(date);
}

function pipelineBadge(labels, state) {
  const [variant, label] = Object.hasOwn(labels, state) ? labels[state] : ['', '未知'];
  return pill(variant, label);
}

function playbackStatusSection(scene, refreshWarning) {
  const panel = el('section', { class: 'stack', 'data-playback-status': true },
    el('h3', {}, '当前播报状态'), refreshWarning);
  const pipeline = scene.pipeline;
  const playback = pipeline?.playback;
  const time = pipelineTime(playback?.as_of);
  if (scene.status !== 'active') {
    panel.append(empty(inactivePlayback[scene.status] || '场次当前状态暂无记录。'));
  } else if (scene.mode === 'shadow') {
    panel.append(empty('影子模式仅记录和评估评论。'));
  } else if (scene.mode !== 'attended' || playback?.available !== true || !time) {
    const unavailable = pipeline?.device_state === 'stale' ? '设备心跳已过期，当前送音待确认。' : '当前播报状态暂不可确认。';
    panel.append(empty(unavailable));
  } else {
    const stage = livePlaybackStages[playback.current_task_status];
    const kind = playbackKinds[playback.current_task_kind] || '播报任务';
    const pending = Number.isInteger(playback.pending_tasks) && playback.pending_tasks >= 0
      ? `待播 ${number(playback.pending_tasks)} 条` : '待播条数暂无记录';
    const receipt = traceStates[playback.last_receipt_status];
    const receiptAt = pipelineTime(playback.last_receipt_at);
    panel.append(el('div', { class: 'notice stack' },
      el('div', { class: 'actions' }, el('strong', {}, stage ? `${kind} · ${stage}` : '暂无在途播报任务'), pill('', pending)),
      el('p', { class: 'muted small' }, receipt && receiptAt ? `最近设备回执 ${receipt} · ${receiptAt}` : '当前场次代次暂无设备回执。')));
  }
  if (time && scene.status === 'active' && scene.mode === 'attended') {
    const generation = Number.isInteger(scene.generation) ? `当前场次代次 ${number(scene.generation)} · ` : '';
    panel.append(el('p', { class: 'muted small' }, `${generation}快照 ${time} · 北京时间`));
  }
  return panel;
}

function traceCard(trace, index) {
  const decision = traceDecisions[trace.decision] || decisionReasons[trace.reason_code] || '评论记录';
  const reason = decisionReasons[trace.reason_code];
  const completedAt = pipelineTime(trace.completed_at);
  const task = trace.task_status === 'completed' && !completedAt
    ? '任务显示已完成，设备完成回执待核实'
    : traceStates[trace.task_status] || (trace.task_id ? '任务状态待确认' : '暂无送音任务');
  const separateReceipt = completedAt && trace.task_status !== 'completed' ? ' · 有设备完成回执' : null;
  const latency = Number.isFinite(trace.receive_to_play_ms) && trace.receive_to_play_ms >= 0
    ? `评论接收至设备起播回执 ${number(trace.receive_to_play_ms)} 毫秒` : null;
  return el('details', { class: 'pipeline-trace', open: index === 0 },
    el('summary', {}, el('strong', {}, pipelineTime(trace.received_at) || '接收时间暂无记录'), ' · ', decision, ' · ', task, separateReceipt),
    el('div', { class: 'pipeline-trace-body' }, reason && reason !== decision && el('p', { class: 'muted small' }, reason),
      latency && el('p', { class: 'small' }, latency),
      el('ol', { class: 'pipeline-stages', 'aria-label': '送音阶段' }, traceStages.map(([key, label]) => {
        const observed = pipelineTime(trace[key]);
        return el('li', { class: observed ? 'observed' : 'muted' }, el('span', {}, label),
          observed ? el('time', { datetime: trace[key] }, observed) : el('span', { class: 'small' }, '暂无记录'));
      })),
      (trace.event_id || trace.task_id) && el('div', { class: 'muted small pipeline-identifiers' },
        trace.event_id && el('div', {}, '评论事件 ', trace.event_id), trace.task_id && el('div', {}, '送音任务 ', trace.task_id))));
}

function latencyCells(item) {
  return [sessionSourceLabel(item.source), number(item.reply_tasks), number(item.sample_count),
    number(item.expired_without_play_count), number(item.p50_ms), number(item.p95_ms)];
}

function drawLatency(section, data) {
  const expanded = section.querySelector('details')?.open;
  const items = Array.isArray(data.items) ? data.items : [];
  const days = Array.isArray(data.days) ? data.days : [];
  const samples = days.flatMap(({ day, items }) => (items || []).map((item) => [day, ...latencyCells(item)]));
  section.replaceChildren(el('div', { class: 'surface-body stack' },
    items.some((item) => item.reply_tasks > 0) ? table(latencyColumns, items.map(latencyCells)) : empty('当前范围内暂无符合条件的回复任务。'),
    samples.length > 0 && el('details', { class: 'pipeline-trace', open: expanded }, el('summary', {}, '查看开场日期明细（北京时间）'),
      table(['日期', ...latencyColumns], samples)),
    data.as_of && el('p', { class: 'muted small' }, `快照 ${datetime(data.as_of)} · 北京时间`)));
}

function sceneLatency(item) {
  if (!item) return null;
  return el('section', { class: 'stack', 'data-scene-reply-latency': true },
    el('h4', {}, '本场回复送音时延'), el('p', { class: 'muted small' }, latencyDescription),
    item.reply_tasks > 0 ? table(latencyColumns, [latencyCells(item)]) : empty('本场暂无符合条件的回复任务。'));
}

function commentOutcomeTable(outcomes, source) {
  if (outcomes == null) return empty('当前服务暂未提供评论处理统计。');
  const { items } = outcomes;
  if (!Array.isArray(items) || items.length > 2 || items.some((item) =>
    !['douyinlive', 'fixture'].includes(item?.source) || (source && item.source !== source) ||
    commentOutcomeRows.some(([key]) => !Number.isSafeInteger(item[key]) || item[key] < 0) ||
    commentOutcomeRows.slice(1).reduce((total, [key]) => total + item[key], 0) !== item.received) ||
    new Set(items.map((item) => item.source)).size !== items.length) {
    return empty('暂时无法核对评论处理统计。');
  }
  if (!items.length) return empty('当前范围内暂无评论处理记录。');
  const columns = ['处理结果', ...items.map((item) => sessionSourceLabel(item.source))];
  return el('div', { class: 'table-scroll' }, el('table', { class: 'data-table' },
    el('thead', {}, el('tr', {}, columns.map((label) => el('th', { scope: 'col' }, label)))),
    el('tbody', {}, commentOutcomeRows.map(([key, label]) => el('tr', {},
      el('th', { scope: 'row' }, label), items.map((item) => el('td', {}, number(item[key]))))))));
}

function pipelineSection(pipeline, source) {
  const traces = Array.isArray(pipeline?.traces) ? pipeline.traces.slice(0, 5) : [];
  const timeText = (label, value) => el('p', { class: 'muted small' }, `${label} ${pipelineTime(value) || '暂无记录'}`);
  return el('section', { class: 'stack pipeline-section' }, el('h3', {}, '送音链路'),
    el('p', { class: 'muted small' }, '音频就绪表示服务端已备好音频。送音完成取自设备回执，观众侧听音需独立核对。'),
    pipeline ? [el('div', { class: 'pipeline-snapshot' },
      el('div', {}, el('h4', {}, '评论源'), pipelineBadge(pipelineSourceStates, pipeline.source_state), timeText('最近评论', pipeline.last_comment_at)),
      el('div', {}, el('h4', {}, '播放设备'), pipelineBadge(pipelineDeviceStates, pipeline.device_state), timeText('最近上报', pipeline.last_device_at)),
      el('div', {}, el('h4', {}, 'USB 送音'), el('span', { class: 'small' }, pipeline.device_state === 'online'
        ? (pipeline.usb_ready ? 'USB 已就绪' : 'USB 待就绪') : 'USB 暂无在线确认'), timeText('最近回执', pipeline.last_receipt_at))),
    el('p', { class: 'muted small' }, `快照 ${pipelineTime(pipeline.as_of) || '时间暂无记录'} · 北京时间`),
    el('section', { class: 'stack', 'data-scene-comment-outcomes': true },
      el('h4', {}, '本场评论处理结果'), el('p', { class: 'muted small' }, commentOutcomeEvidence),
      commentOutcomeTable(pipeline.comment_outcomes, source)),
    sceneLatency(pipeline.reply_latency),
    traces.length ? el('div', { class: 'stack' }, traces.map(traceCard)) : empty('本场暂无评论送音记录。')]
      : empty('本场暂无送音链路记录。'));
}

function transferSections(transfers) {
  if (!Array.isArray(transfers) || !transfers.length) return [];
  return [el('section', { class: 'stack', 'data-device-transfers': true }, el('h3', {}, '设备变更'),
    el('ol', { class: 'pipeline-stages' }, transfers.map(({ occurred_at }) => {
      const localTime = pipelineTime(occurred_at);
      return el('li', { class: 'observed' }, el('span', {}, '同场更换 Android 设备'),
        localTime ? el('time', { datetime: occurred_at }, localTime) : el('span', { class: 'muted small' }, '时间暂无记录'));
    })))];
}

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
  const previous = section.querySelector('select');
  const focused = previous && previous === document.activeElement;
  const selector = el('select', { 'aria-label': '趋势指标' }, options(series, previous?.value || 'reply_count'));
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
  if (focused) selector.focus({ preventScroll: true });
  draw();
}

function sceneStopEvidence(scene) {
  if (scene.mode !== 'attended') return null;
  if (scene.status === 'stopping') return '等待设备停声确认或租约结束';
  if (scene.status !== 'ended') return null;
  if (scene.stop_confirmation === 'device_ack') return '设备已确认停声';
  if (scene.stop_confirmation === 'lease_expired') return '服务端已结束，暂无设备停声确认';
  return scene.started_at ? '暂无设备停声确认记录' : null;
}

export async function showSessionDetail(api, id, roomName, { admin = false, taskId = '', account } = {}) {
  const prefix = admin ? '/admin/analytics' : '/reports';
  const endpoint = `${prefix}/sessions/${encodeURIComponent(id)}`;
  const listenerChecks = listenerChecksPanel(api, endpoint, id, { admin, account });
  const commentReview = !admin && commentReviewPanel(api, endpoint, id);
  const refreshDetail = button('刷新详情', () => {
    listenerChecks.refreshIfOpen();
    return readDetail();
  }, 'btn-small');
  const error = errorArea();
  const playbackWarning = el('p', { class: 'notice warning', role: 'status', hidden: true },
    '当前播报待确认。下方保留上次成功读取的快照。');
  const body = el('div', { class: 'stack' }, empty('正在读取场次…'));
  const detailView = el('div', { class: 'stack' }, el('div', { class: 'actions' }, refreshDetail), error, body,
    commentReview && commentReview.element, listenerChecks.element);
  showDialog(roomName || '场次详情', detailView);
  const modal = detailView.closest('dialog');
  const isOpen = () => modal.open && modal.contains(detailView);
  if (commentReview) commentReview.mount();
  listenerChecks.mount();
  let shown = false;

  async function readDetail() {
    if (refreshDetail.disabled || !isOpen()) return;
    const controller = new AbortController();
    const requestSignal = AbortSignal.any([controller.signal, AbortSignal.timeout(reportReadDeadline)]);
    const cancelOnClose = () => { if (!isOpen()) controller.abort(); };
    modal.addEventListener('close', cancelOnClose);
    refreshDetail.disabled = true;
    refreshDetail.textContent = '读取中…';
    error.hidden = true;
    if (!shown) body.replaceChildren(empty('正在读取场次…'));
    try {
      const { data } = await api(endpoint, { signal: requestSignal });
      if (!isOpen()) return;
      const incidents = data.incidents || [];
      const reason = sessionStatusReason(data);
      const stopEvidence = sceneStopEvidence(data);
      const voiceRecovery = data.status === 'paused' && data.status_reason_code === 'voice_disabled';
      const audioFocusRecovery = data.status === 'paused' && audioFocusReason(data.status_reason_code);
      playbackWarning.hidden = true;
      body.replaceChildren(facts([
        ...(admin ? [['商户', reportMerchant(data)]] : []), ['直播间', data.room_label], ['业务场次编号', data.id],
        ['模式', sessionModeLabel(data.mode)], ['评论来源', sessionSourceLabel(data.source)],
        ['创建时间', datetime(data.created_at)], ['开场时间', datetime(data.started_at)],
        ['结束时间', datetime(data.ended_at)], ['状态', pill(data.status, data.status === 'active' ? '运行中' : null)],
        ...(reason ? [reason] : []), ...(stopEvidence ? [['停声确认', stopEvidence]] : []), ['已播答复', number(data.reply_count)],
        ...(data.narration_count != null ? [['已播讲解', number(data.narration_count)]] : []),
        ['异常次数', number(data.incident_count)], ['场次绑定终端', data.device_id], ['平台场次', data.platform_session_id],
      ]), ...(voiceRecovery ? [notice(`${admin ? '请让商户在' : '请在'}直播配置选择可用的默认音色并保存，再到 Android 手动恢复。`, 'notice warning')] : []),
      ...(audioFocusRecovery ? [notice(`${admin ? '请让商户在' : '请在'}现场 Android 确认系统音频可用，检查 USB 音频后手动恢复。`, 'notice warning')] : []),
      ...(!admin ? [playbackStatusSection(data, playbackWarning)] : []), pipelineSection(data.pipeline, data.source),
      ...transferSections(data.device_transfers), el('h3', {}, '运行异常'),
      incidents.length ? table(['异常类型', '发生时间'], incidents.map((event) => [incidentName(event.code), datetime(event.occurred_at)])) : empty('本场暂无异常记录。'),
      ...(!admin ? [decisionSection(data.comment_decisions)] : []));
      if (commentReview && data.id === id) commentReview.setRoom(data.room_id, data.room_label || roomName);
      listenerChecks.element.hidden = false;
      if (!shown && taskId && data.id === id) listenerChecks.openTask(taskId);
      shown = true;
    } catch (failure) {
      const readError = requestSignal.reason ?? failure;
      if (isOpen() && readError.name !== 'AbortError') {
        if (!shown) body.replaceChildren();
        else if (!admin) playbackWarning.hidden = false;
        error.textContent = readError.name === 'TimeoutError'
          ? (shown ? '读取场次详情超时，仍显示上次成功结果。' : '读取场次详情超时，请重试。')
          : message(readError);
        error.hidden = false;
      }
    } finally {
      modal.removeEventListener('close', cancelOnClose);
      refreshDetail.disabled = false;
      refreshDetail.textContent = '刷新详情';
    }
  }

  await readDetail();
}

export async function renderReports(container, api, mode, { overview = false, userId = '', sessionId = '', taskId = '', account, signal } = {}) {
  const admin = mode === 'admin';
  const prefix = admin ? '/admin/analytics' : '/reports';
  const openScene = (id, roomName, selectedTask = '') => showSessionDetail(api, id, roomName, { admin, taskId: selectedTask, account });
  const range = el('select', { name: 'range_days' }, options([['7', '近 7 天'], ['30', '近 30 天']], 7));
  const scope = el('select', { name: admin ? 'user_id' : 'room_id', disabled: true }, options([['', '正在读取…']], ''));
  const source = el('select', { name: 'source' }, options([
    ['', '全部来源（含本地联调）'], ['douyinlive', sessionSourceLabel('douyinlive')], ['fixture', sessionSourceLabel('fixture')],
  ], ''));
  const refresh = button('刷新', () => load());
  const filters = el('div', { class: 'reports-filters' }, field('时间范围', range),
    field(admin ? '商户' : '直播间', scope), field('评论来源', source), refresh);
  const filterWarning = el('p', { class: 'notice warning', role: 'status', hidden: true });
  const refreshWarning = el('p', { class: 'notice warning', role: 'status', hidden: true });
  const metrics = el('div', { class: 'metrics' });
  const sessionBody = el('div');
  const trendBody = el('div');
  const exceptionBody = el('div');
  const outcomeBody = el('div');
  const latencyBody = el('div');
  const recentStatus = el('div');
  const reportSections = [sessionBody, trendBody, exceptionBody, recentStatus, outcomeBody, latencyBody];
  const windowNode = el('p', { class: 'muted small' });
  const paginationNote = el('p', { class: 'surface-body muted small', hidden: true }, '已展开超过 100 条场次。自动刷新已暂停，已展开的场次仍在当前快照。');
  const sessions = panel(overview ? '最近助播' : '场次明细', '列出当前筛选范围内的会话。', el('div', {}, sessionBody, paginationNote));
  const exceptions = panel('异常分类', '按异常事件次数汇总。', exceptionBody);
  const trends = panel('助播趋势', '按北京时间和场次开场日期统计。', trendBody);
  const outcomes = panel('评论处理结果', `统计筛选范围内已开场的值守场次。${commentOutcomeEvidence}`, outcomeBody);
  outcomes.id = 'report-comment-outcomes';
  const latency = panel('回复送音时延', latencyDescription, latencyBody);
  const current = panel('当前资格与设备', '资格和在线设备按所选商户显示，正在助播随评论来源筛选。', recentStatus,
    el('a', { href: '#/admin/users', class: 'btn btn-small' }, '管理用户'));
  const deviceStatus = admin ? null : deviceStatusPanel(api, { signal });
  const exceptionEvents = overview ? null : exceptionEventsPanel(api, { admin, prefix, signal, formatTime: pipelineTime,
    showDetail: (event) => openScene(event.session_id, event.room_label) });
  const diagnostics = overview ? null : diagnosticSessionsPanel(api, { admin, getFilters: filtersForRequest, signal,
    showDetail: (scene) => openScene(scene.id, scene.room_label) });
  const title = overview ? '平台总览' : (admin ? '数据分析' : '数据统计');
  container.replaceChildren(heading(title, admin ? '查看账号使用和直播运行情况。' : '查看本工作区的助播记录和运行异常。', filters), filterWarning, refreshWarning, metrics,
    ...(deviceStatus ? [deviceStatus.element] : []),
    overview ? el('div', { class: 'report-grid' }, sessions, current) : el('div', { class: 'report-grid' }, trends, exceptions),
    ...(!overview ? [exceptionEvents.element, outcomes, latency, sessions] : []), windowNode, ...(diagnostics ? [diagnostics.element] : []));

  let selectedUser = admin ? userId : '';
  let sequence = 0;
  let rows = [];
  let nextButton = null;
  let shownScope = null;
  let snapshotTime = null;
  let pending = null;
  let reading = false;
  let activeRead;
  let filterReading = false;
  let filterChoices = new Map();
  let timer;
  let realtimeConnected = false;
  let realtime;
  const initialLimit = overview ? 5 : 20;
  const isAttached = () => !signal.aborted && container.isConnected;
  const isVisible = () => isAttached() && document.visibilityState === 'visible';
  const dialogOpen = () => Boolean(document.querySelector('dialog[open]'));

  function filtersForRequest() {
    return { range_days: range.value, [admin ? 'user_id' : 'room_id']: scope.disabled ? selectedUser : scope.value, source: source.value };
  }

  function drawSummary(data, selection) {
    const accounts = data.account_status || {};
    const indicators = admin && overview
      ? [['当前有效用户', accounts.active], ['活跃商户', data.active_users], ['助播场次', data.session_count], ['异常场次', data.incident_session_count]]
      : admin
      ? [['活跃商户', data.active_users], ['助播场次', data.session_count], ['已播答复', data.reply_count], ['异常场次', data.incident_session_count]]
      : [['助播场次', data.session_count], ['已播答复', data.reply_count], ['异常场次', data.incident_session_count], ['异常次数', data.incident_count]];
    metrics.replaceChildren(...indicators.map(([label, value]) => metric(label, value)));
    if (admin && overview) {
      const renewalFocused = recentStatus.contains(document.activeElement);
      const dueSoon = number(accounts.due_soon);
      const renewal = el('a', { href: `#/admin/users${query({ status: 'due_soon', user_id: selection.user_id })}`,
        'aria-label': `查看 14 天内待续期用户，共 ${dueSoon} 位` }, dueSoon);
      recentStatus.replaceChildren(el('div', { class: 'surface-body' }, facts([
        ['14 天内待续期', renewal], ['已过期', number(accounts.expired)], ['已停用', number(accounts.disabled)],
        ['正在助播', number(data.active_sessions)], ['在线设备', number(data.online_devices)], ['快照时间', datetime(data.as_of)],
      ])));
      if (renewalFocused) renewal.focus({ preventScroll: true });
    }
    if (data.window_start && data.window_end) {
      const label = `统计日期 ${businessDay(data.window_start)} 至 ${validityDay(data.window_end)}`;
      const timestamp = pipelineTime(data.as_of);
      windowNode.replaceChildren(label, ...(timestamp ? [' · 快照 ', el('time', { datetime: data.as_of }, timestamp)] : []), ' · 北京时间');
    }
  }

  function updatePagination() {
    const deep = rows.length > maxDashboardPage;
    paginationNote.hidden = !deep;
    refresh.textContent = deep ? '刷新最新 100 条' : '刷新';
  }

  function drawExceptions(data, filters) {
    const focusCode = exceptionBody.contains(document.activeElement) ? document.activeElement.dataset.exceptionCategory : null;
    exceptionEvents.close();
    const { items, snapshot } = data.exceptions;
    const canOpen = typeof snapshot === 'string' && snapshot.length > 0;
    if (!items.length) { exceptionBody.replaceChildren(empty('当前范围内没有异常记录。')); return; }
    exceptionBody.replaceChildren(table(['异常类型', '发生次数'], items.map(({ code, count }) => {
      const label = incidentName(code);
      const total = number(count);
      if (!canOpen) return [label, total];
      const trigger = el('button', { class: 'button-link', type: 'button', 'data-exception-category': code,
        'aria-label': `查看${label}的异常明细`, 'aria-expanded': 'false', 'aria-controls': exceptionEvents.id,
        onclick: () => exceptionEvents.open({ trigger, code, label, total, snapshot, filters, asOf: data.as_of,
          windowStart: data.window_start, windowEnd: data.window_end }) }, label);
      return [trigger, total];
    })));
    if (focusCode) Array.from(exceptionBody.querySelectorAll('[data-exception-category]'))
      .find((button) => button.dataset.exceptionCategory === focusCode)?.focus({ preventScroll: true });
  }

  function drawSessions(data, selection, append = false) {
    const focused = document.activeElement;
    const focusAttribute = focused?.hasAttribute('data-merchant-scene') ? 'data-merchant-scene' : 'data-session-action';
    const focusKey = sessionBody.contains(focused) ? focused.getAttribute(focusAttribute) : null;
    rows = append ? [...rows, ...data.items] : data.items;
    nextButton = null;
    updatePagination();
    if (!rows.length) { sessionBody.replaceChildren(empty('当前范围内没有助播场次。')); return; }
    const columns = [...(admin ? ['商户'] : []), '直播间', '来源', '开场时间', '状态', '已播答复', '异常', '详情'];
    sessionBody.replaceChildren(table(columns, rows.map((item) => [
      ...(admin ? [reportMerchant(item)] : []), item.room_label, sessionSourceLabel(item.source),
      datetime(item.started_at), pill(item.status, item.status === 'active' ? '运行中' : null),
      number(item.reply_count), number(item.incident_count), el('button', { class: 'button-link', type: 'button', 'data-session-action': item.id,
        onclick: () => openScene(item.id, item.room_label) }, '查看'),
    ])));
    if (focusKey) Array.from(sessionBody.querySelectorAll(`[${focusAttribute}]`))
      .find((control) => control.getAttribute(focusAttribute) === focusKey)?.focus({ preventScroll: true });
    if (data.next_cursor) {
      const pageError = errorArea();
      nextButton = button('加载更多', () => loadNext(selection, data.next_cursor, pageError), 'btn-small');
      const footer = el('div', { class: 'pager' }, nextButton);
      sessionBody.append(footer);
      sessionBody.append(pageError);
    }
  }

  async function dashboard(selection, limit, cursor) {
    const controller = new AbortController();
    activeRead = controller;
    const requestSignal = AbortSignal.any([signal, controller.signal, AbortSignal.timeout(reportReadDeadline)]);
    try {
      return await api(`${prefix}/dashboard${query({ ...selection, limit, cursor, overview: overview || undefined })}`,
        { signal: requestSignal });
    } catch (error) {
      throw requestSignal.reason ?? error;
    } finally {
      if (activeRead === controller) activeRead = undefined;
    }
  }

  function setReading(value) {
    reading = refresh.disabled = value;
    if (nextButton) nextButton.disabled = value;
  }

  function schedule() {
    window.clearTimeout(timer);
    if (!realtimeConnected && isVisible() && !reading && rows.length <= maxDashboardPage) {
      timer = window.setTimeout(() => {
        if (dialogOpen() || exceptionEvents?.isOpen()) schedule();
        else if (isVisible()) load(true);
      }, reportRefreshInterval);
    }
  }

  function load(automatic = false) {
    if (!isAttached() || (automatic && (reading || !isVisible() || rows.length > maxDashboardPage))) return;
    const selection = filtersForRequest();
    const key = query(selection);
    const retain = key === shownScope;
    const limit = retain ? Math.min(maxDashboardPage, Math.max(initialLimit, rows.length)) : initialLimit;
    pending = { selection, key, limit, generation: ++sequence, automatic };
    if (!retain) {
      exceptionEvents?.close();
      shownScope = snapshotTime = nextButton = null;
      rows = [];
      updatePagination();
      refreshWarning.hidden = true;
      windowNode.textContent = '';
      for (const section of [metrics, ...reportSections]) {
        section.replaceChildren(empty('正在读取…'));
      }
    }
    return readPending();
  }

  async function readPending() {
    if (reading || !pending || !isAttached()) return;
    setReading(true);
    window.clearTimeout(timer);
    try {
      while (pending && isAttached()) {
        const { selection, key, limit, generation, automatic } = pending;
        pending = null;
        try {
          const { data } = await dashboard(selection, limit);
          if (!isAttached() || generation !== sequence || (automatic && (!isVisible() || dialogOpen() || exceptionEvents?.isOpen()))) continue;
          if (!data?.as_of || !data.summary || !Array.isArray(data.sessions?.items) || (!overview
            && (!Array.isArray(data.trends?.items) || !Array.isArray(data.exceptions?.items) || !data.playback_latency))) {
            throw new Error('报表返回的数据不完整。');
          }
          drawSummary({ ...data.summary, as_of: data.as_of, window_start: data.window_start, window_end: data.window_end }, selection);
          drawSessions(data.sessions, selection);
          if (!overview) {
            drawTrends(trendBody, data.trends.items);
            drawExceptions(data, selection);
            outcomeBody.replaceChildren(commentOutcomeTable(data.comment_outcomes, selection.source));
            drawLatency(latencyBody, data.playback_latency);
          }
          shownScope = key;
          snapshotTime = data.as_of;
          refreshWarning.hidden = true;
        } catch (error) {
          if (!isAttached() || generation !== sequence || error.name === 'AbortError') continue;
          const timedOut = error.name === 'TimeoutError';
          if (shownScope === key) {
            refreshWarning.textContent = timedOut
              ? '刷新报表超时，仍显示上次成功读取的快照。'
              : `刷新报表失败，仍显示上次成功读取的快照。${message(error)}`;
            refreshWarning.hidden = false;
          } else {
            metrics.replaceChildren(loadError(timedOut ? new Error('读取报表超时，请重试。') : error, () => load()));
            for (const section of reportSections) section.replaceChildren(empty('暂时无可用数据。'));
          }
        }
      }
    } finally {
      setReading(false);
      schedule();
    }
  }

  async function loadNext(selection, cursor, pageError) {
    if (reading || !isAttached()) return;
    const generation = sequence;
    setReading(true);
    window.clearTimeout(timer);
    pageError.hidden = true;
    try {
      const { data } = await dashboard(selection, initialLimit, cursor);
      if (!isAttached() || generation !== sequence) return;
      if (data.as_of !== snapshotTime) throw new Error('场次快照已经变化，请刷新后继续。');
      drawSessions(data.sessions, selection, true);
    } catch (error) {
      if (isAttached() && generation === sequence && error.name !== 'AbortError') {
        pageError.textContent = error.name === 'TimeoutError' ? '读取更多场次超时，请重试。' : message(error);
        pageError.hidden = false;
      }
    } finally {
      setReading(false);
      if (pending) await readPending();
      else schedule();
    }
  }

  function drawFilterOptions(failed = false) {
    const selection = scope.disabled ? selectedUser : scope.value;
    const choices = [...filterChoices];
    if (selection && !filterChoices.has(selection)) choices.push([selection, admin ? '当前所选商户' : '当前所选直播间']);
    scope.replaceChildren(...options([['', admin ? '全部商户' : '全部直播间'], ...choices], selection));
    scope.disabled = failed && !choices.length;
  }

  async function loadFilter() {
    if (filterReading || !isAttached()) return;
    filterReading = true;
    filterWarning.hidden = true;
    const choices = new Map();
    try {
      for await (const items of readCursorPages(api, admin ? '/admin/users' : '/rooms', signal)) {
        for (const item of items) choices.set(item.id,
          admin ? merchantDisplayName(item.workspace_name, item.username) : item.label || item.room_key);
      }
      if (!isAttached()) return;
      filterChoices = choices;
      drawFilterOptions();
    } catch (error) {
      if (!isAttached() || error.name === 'AbortError') return;
      for (const [id, label] of choices) filterChoices.set(id, label);
      drawFilterOptions(true);
      filterWarning.replaceChildren('筛选选项尚未全部读到。 ', button('重试读取筛选选项', loadFilter, 'btn-small'));
      filterWarning.hidden = false;
    } finally {
      filterReading = false;
    }
  }

  function changeFilters() {
    activeRead?.abort();
    selectedUser = scope.disabled ? selectedUser : scope.value;
    diagnostics?.filterChanged();
    load();
  }
  range.addEventListener('change', changeFilters);
  scope.addEventListener('change', changeFilters);
  source.addEventListener('change', changeFilters);
  document.addEventListener('visibilitychange', () => {
    if (isVisible() && realtimeConnected && !reading) load(true);
    else schedule();
  }, { signal });
  signal.addEventListener('abort', () => window.clearTimeout(timer), { once: true });
  await Promise.all([loadFilter(), load(), deviceStatus?.load(),
    !admin && sessionId && isAttached() ? openScene(sessionId, undefined, taskId) : undefined]);
  if (isAttached()) {
    realtime = subscribeSse('/events', {
      signal,
      onStatus: (status) => {
        realtimeConnected = status === 'open';
        window.clearTimeout(timer);
        if (!realtimeConnected) schedule();
      },
      onEvent: (event) => {
        const topics = event.data?.topics;
        if ((!Array.isArray(topics) || topics.includes('*') || topics.includes('analytics') || topics.includes('dashboard'))
          && isVisible() && !dialogOpen() && !exceptionEvents?.isOpen()) load(true);
      },
    });
  }
}
