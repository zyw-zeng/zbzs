import { el, button, heading, panel, table, empty, pill } from './ui.js';

const units = new Intl.NumberFormat('zh-CN');
const localTime = new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'Asia/Shanghai', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23',
});

const metricLabels = [
  ['active_sessions', '进行中场次'], ['online_devices', '在线设备'], ['queue_waiting', '待发任务'],
  ['source_faults', '评论源异常'], ['tts_faults', '语音合成异常'], ['device_faults', '设备异常'],
];
const sourceModes = { fixture: '本地联调模式', configured: '正式评论源已配置', disabled: '评论源未配置' };
const workerStates = { online: ['active', '在线'], stale: ['expired', '心跳过期'], stopped: ['disabled', '已停止'] };
const sourceStates = {
  connected: ['active', '评论源已连接'], starting: ['starting', '正在连接评论源'], expired: ['expired', '评论源租约已过期'],
  inactive: ['', '评论源未连接'], fixture: ['', '本地联调源'],
};
const deviceStates = { online: ['active', '设备在线'], stale: ['expired', '设备心跳过期'], missing: ['', '设备暂无上报'] };
const sessionModes = { attended: '值守助播', shadow: '影子模式' };
const alertSeverities = { error: ['failed', '错误'], warning: ['expired', '警告'] };
const taskKinds = { reply: '答复', narration: '讲解' };
const taskStatuses = { queued: '排队', generating: '合成中', ready: '待发', dispatched: '已下发', accepted: '已接收', playing: '播放中' };
const faultLabels = {
  worker_not_online: '暂无在线后台进程', source_faults: '评论源故障', tts_faults: '语音合成故障', device_faults: '设备故障',
  source_disconnected: '评论源断连', source_offline: '直播间已离线', source_ended: '平台直播已结束',
  source_unavailable: '评论源不可用', source_lease_expired: '评论源租约已过期', source_not_found: '评论源找不到房间',
  platform_session_changed: '平台直播场次已变化', authorization_revoked: '授权已撤销',
  tts_timeout: '语音合成超时', tts_unconfigured: '语音服务未配置', tts_provider_error: '语音服务返回错误',
  tts_http_error: '语音服务请求失败', tts_transport_error: '语音服务连接异常', tts_invalid_audio: '音频校验失败',
  tts_audio_too_long: '合成音频超过 12 秒', audio_storage_error: '音频存储失败', voice_unavailable: '音色不可用',
  device_disconnected: '设备已断开', device_heartbeat_timeout: '设备心跳超时', device_route_unavailable: '音频路由不可用',
  device_playback_failed: '设备播放失败', usb_unavailable: 'USB 路由不可用', lease_expired: '播报租约已过期',
  narration_changed: '讲解稿已撤回或变更', product_fact_changed: '商品资料已撤回或变更',
};

function count(value) { return value == null ? '—' : units.format(value); }

function time(value) {
  const date = new Date(value);
  return value && Number.isFinite(date.valueOf()) ? localTime.format(date) : '—';
}

function badge(choices, value) {
  const [style, label] = Object.hasOwn(choices, value) ? choices[value] : ['', '未知'];
  return pill(style, label);
}

function faultName(code) {
  if (Object.hasOwn(faultLabels, code)) return faultLabels[code];
  return typeof code === 'string' && /^[a-z][a-z0-9_]{0,63}$/.test(code) ? code : '其他运行异常';
}

function detail(label, value) {
  return value && el('div', { class: 'muted small' }, label, ' ', time(value));
}

function group(label, ...values) {
  return el('div', { class: 'operation-cell' }, el('div', { class: 'muted small' }, label), values);
}

function sessionRow(session) {
  const task = [taskKinds[session.current_task_kind], taskStatuses[session.current_task_status]].filter(Boolean).join(' · ');
  const source = session.source === 'fixture' ? '本地联调' : session.source === 'douyinlive' ? '正式来源' : null;
  const status = session.status === 'active' ? pill('active', '进行中') : pill(session.status);
  const usb = session.device_state === 'online' ? (session.usb_ready ? 'USB 已就绪' : 'USB 待就绪') : 'USB 暂无在线确认';
  return el('li', { class: 'operations-session' },
    el('div', { class: 'operation-cell operation-identity' }, el('h3', {}, session.room_label || '直播间'),
      el('div', { class: 'muted small' }, [session.workspace_name, sessionModes[session.mode], source].filter(Boolean).join(' · ')), status),
    group('评论源', badge(sourceStates, session.source_state),
      session.last_comment_at ? detail('最近评论', session.last_comment_at) : el('div', { class: 'muted small' }, '暂无评论记录'),
      detail('来源租约', session.source_lease_expires_at)),
    group('设备', badge(deviceStates, session.device_state), el('div', { class: 'small' }, usb),
      detail('最近上报', session.device_seen_at), detail('播报租约', session.lease_expires_at)),
    group('播放队列', el('div', {}, `${count(session.pending_tasks)} 条待发`),
      session.oldest_task_age_seconds != null && session.pending_tasks > 0
        && el('div', { class: 'muted small' }, `最长等待 ${count(session.oldest_task_age_seconds)} 秒`),
      task && el('div', { class: 'small' }, task), detail('最近回执', session.last_receipt_at)),
    group('最近异常', session.last_fault_code ? pill('failed', faultName(session.last_fault_code)) : el('div', { class: 'muted small' }, '暂无异常记录'),
      detail('发生时间', session.last_fault_at)));
}

function snapshotPanels(data) {
  const summary = data.summary || {};
  const workers = data.workers || [];
  const sessions = data.sessions || [];
  const alerts = data.alerts || [];
  const metrics = el('div', { class: 'metrics operations-metrics' }, metricLabels.map(([key, label]) =>
    el('div', { class: 'surface metric' }, el('span', {}, label), el('strong', {}, count(summary[key])))));
  const workerPanel = panel('后台工作进程', sourceModes[data.source_mode] || '评论源状态未知', workers.length
    ? table(['实例', '状态', '时间记录', '语音 / 模型配置'], workers.map((worker) => [
      el('div', { class: 'operation-cell' }, worker.id), badge(workerStates, worker.status),
      el('div', { class: 'operation-cell' }, detail('启动', worker.started_at), detail('心跳', worker.seen_at), detail('停止', worker.stopped_at)),
      el('div', { class: 'operation-cell' }, `语音${worker.tts_configured ? '已配置' : '未配置'}`,
        el('div', { class: 'muted small' }, `模型${worker.model_configured ? '已配置' : '未配置'}`)),
    ]))
    : empty('暂无工作进程上报。'));
  const alertPanel = panel('运维告警', '查看当前告警和发生次数。', alerts.length
    ? el('ul', { class: 'operations-alerts' }, alerts.map((alert) => el('li', {},
      badge(alertSeverities, alert.severity),
      el('span', {}, faultName(alert.code)), el('strong', {}, count(alert.count)))))
    : empty('当前暂无告警。'));
  const sessionPanel = panel('场次状态', '显示准备中、进行中、暂停和结束中的场次，最多 30 场。', sessions.length
    ? el('ul', { class: 'operations-sessions' }, sessions.map(sessionRow)) : empty('当前暂无场次记录。'));
  return [metrics, el('div', { class: 'report-grid' }, workerPanel, alertPanel), sessionPanel];
}

export async function renderOperations(container, api) {
  const timestamp = el('span', { class: 'muted small', role: 'status' });
  const refresh = button('刷新诊断', load);
  const error = el('div', { class: 'actions', hidden: true }, el('p', { class: 'inline-error', role: 'alert' }, '运行诊断加载失败，请重试。'), button('重试', load));
  const snapshot = el('div', { class: 'stack' }, empty('正在读取运行诊断…'));
  let hasSnapshot = false;
  container.replaceChildren(heading('运行诊断', '连接和队列为当前快照，异常统计近 15 分钟。',
    el('div', { class: 'actions' }, timestamp, refresh)), error, snapshot);

  async function load() {
    if (refresh.disabled) return;
    refresh.disabled = true;
    refresh.textContent = '读取中…';
    error.hidden = true;
    snapshot.setAttribute('aria-busy', 'true');
    if (!hasSnapshot) snapshot.replaceChildren(empty('正在读取运行诊断…'));
    try {
      const { data } = await api('/admin/operations?limit=30');
      snapshot.replaceChildren(...snapshotPanels(data));
      timestamp.textContent = `快照 ${time(data.as_of)} · 北京时间`;
      hasSnapshot = true;
    } catch (failure) {
      if (failure.name !== 'AbortError') {
        error.hidden = false;
        if (!hasSnapshot) snapshot.replaceChildren();
      }
    } finally {
      snapshot.removeAttribute('aria-busy');
      refresh.textContent = '刷新诊断';
      refresh.disabled = false;
    }
  }

  await load();
}
