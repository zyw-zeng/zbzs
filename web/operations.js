import { el, button, heading, panel, table, empty, pill, datetime } from './ui.js';
import { showSessionDetail, sourceFaultName } from './reports.js';
import { componentFaultReason, sessionStatusReason } from './session-status-reason.js';
import { subscribeSse } from './api.js';

const units = new Intl.NumberFormat('zh-CN');
const refreshInterval = 15_000;
const readDeadlineMs = 10_000;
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
const deviceStates = {
  online: ['active', '设备在线'], stale: ['expired', '设备心跳过期'], missing: ['', '设备暂无上报'], revoked: ['disabled', '设备已停用'],
};
const sessionModes = { attended: '值守助播', shadow: '影子模式' };
const alertSeverities = { error: ['failed', '错误'], warning: ['expired', '警告'] };
const deliveryStates = {
  configured: ['', '投递地址已配置'], unconfigured: ['', '未配置通知投递'], invalid: ['expired', '投递配置无效'],
};
const drilldownAlerts = {
  source_faults: { label: '评论源故障', unit: '次', sceneCount: '本场评论源故障', sceneUnit: '次', timeLabel: '最近故障时间' },
  tts_faults: { label: '语音合成故障', unit: '次', sceneCount: '本场语音合成故障', sceneUnit: '次', timeLabel: '最近故障时间' },
  device_faults: { label: '设备故障', unit: '次', sceneCount: '本场设备故障', sceneUnit: '次', timeLabel: '最近故障时间' },
  reply_queue_backlog: { label: '回复队列积压', unit: '个场次', sceneCount: '待发回复', sceneUnit: '条', timeLabel: '最早进入队列' },
  reply_latency_over_budget: { label: '回复起播时延超限', unit: '条任务', sceneCount: '超限回复', sceneUnit: '条', timeLabel: '最近超限起播回执' },
  lease_flapping: { label: '租约或心跳反复异常', unit: '个场次', sceneCount: '相关异常', sceneUnit: '次', timeLabel: '最近租约或心跳异常' },
};
const taskKinds = { reply: '答复', narration: '讲解' };
const taskStatuses = { queued: '排队', generating: '合成中', ready: '待发', dispatched: '已下发', accepted: '已接收', playing: '播放中' };
const faultLabels = {
  worker_not_online: '暂无在线后台进程',
  authorization_revoked: '授权已撤销',
  password_changed: '商户已修改账号密码',
  tts_quota_exhausted: 'MiniMax 今日调用额度已用完', model_quota_exhausted: 'DeepSeek 今日调用额度已用完',
  model_quota_unavailable: '暂时无法核对 DeepSeek 调用额度',
  voice_disabled: '播报音色已停用',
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
  if (Object.hasOwn(drilldownAlerts, code)) return drilldownAlerts[code].label;
  const knownReason = sourceFaultName(code) || componentFaultReason(code);
  if (knownReason) return knownReason;
  if (Object.hasOwn(faultLabels, code)) return faultLabels[code];
  return typeof code === 'string' && /^[a-z][a-z0-9_]{0,63}$/.test(code) ? code : '其他运行异常';
}

function detail(label, value) {
  return value && el('div', { class: 'muted small' }, label, ' ', time(value));
}

function group(label, ...values) {
  return el('div', { class: 'operation-cell' }, el('div', { class: 'muted small' }, label), values);
}

function sceneStatus(status) { return status === 'active' ? pill('active', '进行中') : pill(status); }

function sceneAction(scene, context, openScene) {
  if (!scene.id) return null;
  return el('button', { type: 'button', class: 'btn btn-small', id: `operations-${context}-${scene.id}`,
    'aria-label': `查看场次 ${scene.room_label || '直播间'}`, onclick: () => openScene(scene) }, '查看场次');
}

function sessionRow(session, openScene) {
  const playbackAvailable = session.playback_available === true;
  const task = playbackAvailable
    ? [taskKinds[session.current_task_kind], taskStatuses[session.current_task_status]].filter(Boolean).join(' · ') : '';
  const playbackLabel = playbackAvailable ? task || '当前无播报任务' : '当前送音待确认';
  const source = session.source === 'fixture' ? '本地联调' : session.source === 'douyinlive' ? '正式来源' : null;
  const usb = session.device_state === 'online' ? (session.usb_ready ? 'USB 已就绪' : 'USB 待就绪') : 'USB 暂无在线确认';
  const hasReplyQueue = session.reply_queue_waiting != null
    && session.status === 'active' && session.mode === 'attended' && session.source === 'douyinlive';
  const alerts = session.alert_codes || [];
  const reason = sessionStatusReason(session);
  return el('li', { class: 'operations-session' },
    el('div', { class: 'operation-cell operation-identity' }, el('h3', {}, session.room_label || '直播间'),
      el('div', { class: 'muted small' }, [session.workspace_name, sessionModes[session.mode], source].filter(Boolean).join(' · ')),
      sceneStatus(session.status), reason && el('div', { class: 'muted small' }, `${reason[0]} ${reason[1]}`),
      el('div', {}, sceneAction(session, 'session', openScene))),
    group('评论源', badge(sourceStates, session.source_state),
      session.last_comment_at ? detail('最近评论', session.last_comment_at) : el('div', { class: 'muted small' }, '暂无评论记录'),
      detail('来源租约', session.source_lease_expires_at)),
    group('设备', badge(deviceStates, session.device_state), el('div', { class: 'small' }, usb),
      detail('最近上报', session.device_seen_at), detail('播报租约截止', session.lease_expires_at),
      playbackAvailable && session.lease_holder_code
        && el('div', { class: 'muted small' }, '租约终端 ', el('code', {}, session.lease_holder_code))),
    group('播放队列', el('div', {}, playbackLabel), el('div', { class: 'small' }, `待发记录 ${count(session.pending_tasks)} 条`),
      session.oldest_task_age_seconds != null && session.pending_tasks > 0
        && el('div', { class: 'muted small' }, `最长等待 ${count(session.oldest_task_age_seconds)} 秒`),
      hasReplyQueue && el('div', { class: 'small' }, `回复待发 ${count(session.reply_queue_waiting)} 条`,
        session.oldest_reply_wait_seconds != null ? ` · 最长等待 ${count(session.oldest_reply_wait_seconds)} 秒` : ''),
      detail('最近回执（含历史）', session.last_receipt_at)),
    group('异常与告警', alerts.length > 0 && el('div', { class: 'operations-alert-badges' },
      alerts.map((code) => pill('expired', faultName(code)))),
      session.last_fault_code ? pill('failed', faultName(session.last_fault_code)) : el('div', { class: 'muted small' }, '暂无异常记录'),
      detail('发生时间', session.last_fault_at)));
}

function affectedScenes(alert, kind, openScene, expanded) {
  const scenes = alert.scenes || [];
  if (!kind || !scenes.length) return null;
  const summary = alert.scene_count > scenes.length
    ? `受影响场次 · 显示 ${count(scenes.length)} / ${count(alert.scene_count)} 场` : '受影响场次';
  return el('details', { class: 'operations-affected', 'data-alert-code': alert.code, open: expanded.has(alert.code) },
    el('summary', { id: `operations-alert-${alert.code}`, 'aria-label': `${kind.label}的${summary}` }, summary),
    el('ul', { class: 'operations-affected-scenes' }, scenes.map((scene) => {
      const reason = sourceFaultName(scene.last_fault_code) || componentFaultReason(scene.last_fault_code);
      return el('li', {}, el('div', { class: 'operation-cell' }, el('strong', {}, scene.room_label || '直播间'),
        el('div', { class: 'muted small' }, scene.workspace_name, scene.workspace_name && ' · ', sceneStatus(scene.status)),
        el('div', { class: 'small' }, `${kind.sceneCount} ${count(scene.count)} ${kind.sceneUnit}`),
        reason && el('div', { class: 'small' }, '最近原因 ', reason),
        detail(kind.timeLabel, scene.observed_at)), sceneAction(scene, alert.code, openScene));
    })));
}

function alertThresholds(limits) {
  if (!limits) return null;
  const window = count(limits.window_minutes);
  return el('div', { class: 'surface-body stack small' }, el('strong', {}, '播报告警条件'),
    el('ul', { class: 'operations-thresholds muted' },
      el('li', {}, `抖音值守场次的待发回复达到 ${count(limits.queue_waiting_replies)} 条，或最久等待达到 ${count(limits.queue_wait_seconds)} 秒。`),
      el('li', {}, `近 ${window} 分钟内收到的首次有效设备起播回执，距服务端收到评论超过 ${count(limits.reply_latency_ms)} 毫秒。`),
      el('li', {}, `同场近 ${window} 分钟内评论源租约、播报租约或设备心跳过期累计达到 ${count(limits.lease_incidents)} 次。`)));
}

function notificationDelivery(delivery, renewalsScheduled) {
  if (!delivery || !Object.hasOwn(deliveryStates, delivery.status)) return null;
  const record = [
    delivery.last_attempt_at && `最近尝试 ${datetime(delivery.last_attempt_at)}`,
    delivery.last_delivered_at && `最近接收服务接受 ${datetime(delivery.last_delivered_at)}`,
  ].filter(Boolean);
  return el('section', { class: 'surface-body stack small', 'aria-labelledby': 'operations-delivery-title' },
    el('div', { class: 'actions' }, el('strong', { id: 'operations-delivery-title' }, '通知投递'),
      badge(deliveryStates, delivery.status)),
    el('div', {}, `当前${renewalsScheduled ? '通知' : '告警'} · 待投递 ${count(delivery.pending)} · 重试中 ${count(delivery.retrying)} · 接收服务已接受 ${count(delivery.delivered)}`),
    el('div', { class: 'muted' }, record.length ? `${record.join(' · ')}（北京时间）` : '暂无投递记录。'));
}

function renewalReminders(reminders) {
  if (!reminders || !['scheduled', 'disabled', 'invalid'].includes(reminders.status)) return null;
  const { status, time: scheduledTime, due_soon: dueSoon } = reminders;
  const validTime = typeof scheduledTime === 'string' && /^(?:[01]\d|2[0-3]):[0-5]\d$/.test(scheduledTime);
  const schedule = status === 'disabled' ? '未启用自动提醒' : status === 'scheduled' && validTime
    ? ['配置时点 · 每日 ', el('time', { datetime: scheduledTime }, scheduledTime), '（北京时间）']
    : '提醒配置无效';
  return el('section', { class: 'surface-body stack small', 'aria-labelledby': 'operations-renewal-title' },
    el('strong', { id: 'operations-renewal-title' }, '待续期提醒'),
    el('div', { class: 'muted' }, schedule),
    el('div', { class: 'actions' },
      el('span', {}, Number.isSafeInteger(dueSoon) && dueSoon >= 0 ? `14 天内待续期 ${count(dueSoon)} 位` : '待续期人数未返回'),
      el('a', { id: 'operations-renewal-users', href: '#/admin/users?status=due_soon' }, '查看待续期名单')));
}

function snapshotPanels(data, openScene, expanded) {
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
  const alertPanel = panel('运维告警', '汇总可包含已结束的场次。场次列表标注当前可见场次。', el('div', {}, alerts.length
    ? el('ul', { class: 'operations-alerts' }, alerts.map((alert) => {
      const kind = Object.hasOwn(drilldownAlerts, alert.code) ? drilldownAlerts[alert.code] : null;
      const unit = kind ? ` ${kind.unit}` : '';
      return el('li', {}, badge(alertSeverities, alert.severity),
        el('span', {}, faultName(alert.code)), el('strong', {}, `${count(alert.count)}${unit}`),
        affectedScenes(alert, kind, openScene, expanded));
    })) : empty('当前暂无告警。'), alertThresholds(data.alert_limits),
    notificationDelivery(data.notification_delivery, data.renewal_reminders?.status === 'scheduled'),
    renewalReminders(data.renewal_reminders)));
  const sessionPanel = panel('场次状态', '显示准备中、进行中、暂停和结束中的场次，最多 30 场。', sessions.length
    ? el('ul', { class: 'operations-sessions' }, sessions.map((session) => sessionRow(session, openScene))) : empty('当前暂无场次记录。'));
  return [metrics, el('div', { class: 'report-grid' }, workerPanel, alertPanel), sessionPanel];
}

export async function renderOperations(container, api, signal) {
  const timestamp = el('span', { class: 'muted small' });
  const refresh = button('刷新诊断', load);
  const errorMessage = el('p', { class: 'inline-error', role: 'alert' });
  const retry = button('重试', load);
  const error = el('div', { class: 'actions', hidden: true }, errorMessage, retry);
  const snapshot = el('div', { class: 'stack' }, empty('正在读取运行诊断…'));
  const expanded = new Set();
  const openScene = (scene) => showSessionDetail(api, scene.id, scene.room_label, { admin: true });
  let lastTime = '';
  let refreshTimer;
  let reading = false;
  let stopped = false;
  let realtimeConnected = false;
  let realtime;
  container.replaceChildren(heading('运行诊断', '连接和队列显示当前快照。',
    el('div', { class: 'actions' }, timestamp, refresh)), error, snapshot);

  function attached() { return !stopped && !signal.aborted && container.isConnected; }
  function visible() { return attached() && document.visibilityState === 'visible'; }

  function visibilityChanged() {
    window.clearTimeout(refreshTimer);
    if (visible()) load();
  }

  function stop() {
    stopped = true;
    window.clearTimeout(refreshTimer);
    realtime?.();
    document.removeEventListener('visibilitychange', visibilityChanged);
    signal.removeEventListener('abort', stop);
  }

  function drawSnapshot(data) {
    for (const disclosure of snapshot.querySelectorAll('details[data-alert-code]')) {
      const code = disclosure.dataset.alertCode;
      if (disclosure.open) expanded.add(code);
      else expanded.delete(code);
    }
    const focused = document.activeElement;
    const focusId = snapshot.contains(focused) && focused.id;
    const summaryId = focusId && focused.closest('details')?.querySelector('summary')?.id;
    snapshot.replaceChildren(...snapshotPanels(data, openScene, expanded));
    if (focusId) (document.getElementById(focusId) || (summaryId && document.getElementById(summaryId)) || refresh)
      .focus({ preventScroll: true });
  }

  async function load() {
    if (reading || !visible()) return;
    reading = true;
    window.clearTimeout(refreshTimer);
    refresh.setAttribute('aria-disabled', 'true');
    retry.setAttribute('aria-disabled', 'true');
    refresh.textContent = '读取中…';
    snapshot.setAttribute('aria-busy', 'true');
    if (!lastTime) snapshot.replaceChildren(empty('正在读取运行诊断…'));
    const requestSignal = AbortSignal.any([signal, AbortSignal.timeout(readDeadlineMs)]);
    try {
      const { data } = await api('/admin/operations?limit=30', { signal: requestSignal });
      requestSignal.throwIfAborted();
      // The browser restores focus to the opener when the modal closes.
      if (!attached() || document.querySelector('dialog[open]')) return;
      drawSnapshot(data);
      lastTime = time(data.as_of);
      timestamp.textContent = `快照 ${lastTime} · 北京时间`;
      error.hidden = true;
    } catch (failure) {
      if (attached()) {
        const timeout = failure.name === 'TimeoutError';
        errorMessage.textContent = `${timeout ? '读取运行诊断超时。' : '运行诊断读取失败。'}${lastTime
          ? '下方保留上次成功的快照。' : '请重试。'}`;
        error.hidden = false;
        if (lastTime) timestamp.textContent = `上次成功快照 ${lastTime} · 北京时间`;
        else snapshot.replaceChildren();
      }
    } finally {
      snapshot.removeAttribute('aria-busy');
      refresh.textContent = '刷新诊断';
      refresh.removeAttribute('aria-disabled');
      retry.removeAttribute('aria-disabled');
      reading = false;
      if (visible() && !realtimeConnected) refreshTimer = window.setTimeout(load, refreshInterval);
    }
  }

  if (!attached()) return;
  signal.addEventListener('abort', stop, { once: true });
  document.addEventListener('visibilitychange', visibilityChanged);
  await load();
  if (attached()) {
    realtime = subscribeSse('/events', {
      signal,
      onStatus: (status) => {
        realtimeConnected = status === 'open';
        window.clearTimeout(refreshTimer);
        if (!realtimeConnected && visible() && !reading) refreshTimer = window.setTimeout(load, refreshInterval);
      },
      onEvent: (event) => {
        const topics = event.data?.topics;
        if ((!Array.isArray(topics) || topics.includes('*') || topics.includes('operations')) && visible()) load();
      },
    });
  }
}
