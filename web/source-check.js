import { el, button, facts, notice, showDialog } from './ui.js';

const checkDeadlineMs = 20_000;
const probeLabels = {
  online: '房间在线', offline: '房间未开播', account_no_room: '账号暂无直播间', not_found: '评论源找不到直播间',
  unknown: '房间状态待确认', unavailable: '评论源暂不可用', not_configured: '评论源未配置', fixture: '本地联调模式',
};
const observationLabels = {
  not_checked: '本次未观察评论', received: '已收到评论', no_comment: '观察期间未收到评论',
  unverified_comment: '收到待核对的评论样本', not_confirmed: '评论连接状态待确认',
  connection_closed: '观察连接提前关闭', offline: '观察期间房间转为离线', account_no_room: '观察期间账号失去直播间',
  ended: '观察期间直播结束', not_found: '观察期间找不到直播间', unknown: '观察期间房间状态待确认', unavailable: '观察期间评论源不可用',
};
const shanghai = new Intl.DateTimeFormat('zh-CN', { timeZone: 'Asia/Shanghai', hourCycle: 'h23',
  year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', second: '2-digit' });

function formatTime(value) {
  if (typeof value !== 'string' || !value) return null;
  const date = new Date(value);
  return Number.isFinite(date.valueOf()) ? shanghai.format(date) : null;
}

function resultFields(data, roomId) {
  const checkedAt = formatTime(data?.as_of);
  if (data?.room_id !== roomId || !checkedAt
    || !Object.hasOwn(probeLabels, data.source_probe) || !Object.hasOwn(observationLabels, data.source_observation)) {
    throw new Error('Invalid source check result');
  }
  const fields = [['房间状态', probeLabels[data.source_probe]], ['评论观察', observationLabels[data.source_observation]]];
  if (data.source_observation !== 'not_checked' && Number.isInteger(data.observation_seconds) && data.observation_seconds > 0) {
    fields.push(['观察窗口', `${data.observation_seconds} 秒`]);
  }
  const observation = data.observation;
  const received = formatTime(observation?.received_at);
  const sourceTime = formatTime(observation?.source_at);
  const fresh = data.source_observation === 'received' && observation?.fresh_comment === true && received && sourceTime;
  if (received || data.source_observation === 'received' || data.source_observation === 'unverified_comment') {
    fields.push(['服务端接收时间', received || '待核对'], ['评论时间', sourceTime || '待核对'],
      ['评论时间验证', fresh ? '已核实为本次检查期间及时到达的新评论' : '样本尚未通过新鲜性校验']);
  }
  fields.push(['检查时间', `${checkedAt} · 北京时间`]);
  return [facts(fields), data.source_probe === 'online' && !fresh
    && el('p', { class: 'muted small' }, '可请观众在当前直播间发一条普通评论，再重新检查。')];
}

function checkError(error) {
  if (error.name === 'TimeoutError') return '弹幕接入检查超时，未取得本次结果。请重新检查。';
  if (error.status === 429) {
    const seconds = error.details?.retry_after_seconds;
    return Number.isInteger(seconds) && seconds > 0
      ? `检查请求较频繁，请等待 ${seconds} 秒后重试。` : '检查请求较频繁，请稍后重试。';
  }
  if (error.status === 403) return '该直播间当前没有有效授权，请联系管理员核对。';
  if (error.status === 404) return '该直播间当前无法检查，请刷新直播配置后重试。';
  if (error.status === 405) return '当前服务版本暂未提供弹幕接入检查，请联系管理员。';
  if (error.status === 401) return '登录会话已失效，请重新登录。';
  if (error.name === 'TypeError') return '网络连接异常，请重新检查。';
  return '暂时无法完成检查，请重试。';
}

export function showSourceCheck(api, room, signal) {
  if (signal.aborted || !room.authorized || !room.id) return;
  const content = el('div', { class: 'stack', role: 'status' });
  const again = button('重新检查', load, 'btn-small');
  const view = el('div', { class: 'stack' }, el('strong', {}, room.label || room.room_key), content, again);
  let request = null;
  showDialog('弹幕接入检查', view);
  const dialog = view.closest('dialog');
  const open = () => dialog.open && view.isConnected && !signal.aborted;

  function cleanup() {
    request?.abort();
    request = null;
    dialog.removeEventListener('close', closed);
    signal.removeEventListener('abort', cleanup);
  }

  function closed() { if (!dialog.open || !view.isConnected) cleanup(); }

  async function load() {
    if (request || !open()) return;
    const controller = new AbortController();
    request = controller;
    const current = () => request === controller && open();
    again.disabled = true;
    content.replaceChildren(notice('正在检查，通常需要约 10 秒。'),
      el('p', { class: 'muted small' }, '检查期间可请观众在当前直播间发一条普通评论。'));
    const requestSignal = AbortSignal.any([controller.signal, AbortSignal.timeout(checkDeadlineMs)]);
    try {
      const { data } = await api(`/rooms/${encodeURIComponent(room.id)}/source-check`, {
        method: 'POST', body: {}, signal: requestSignal,
      });
      requestSignal.throwIfAborted();
      if (current()) content.replaceChildren(...resultFields(data, room.id).filter(Boolean));
    } catch (error) {
      const failure = requestSignal.reason ?? error;
      if (current() && failure.name !== 'AbortError') content.replaceChildren(notice(checkError(failure), 'inline-error'));
    } finally {
      if (request === controller) {
        request = null;
        again.disabled = !open();
      }
    }
  }

  dialog.addEventListener('close', closed);
  signal.addEventListener('abort', cleanup, { once: true });
  load();
}
