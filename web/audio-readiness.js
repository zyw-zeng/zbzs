import { idempotencyKey } from './api.js';
import { el, button, panel, facts, empty, notice, datetime, showDialog, closeDialog } from './ui.js';

const counts = new Intl.NumberFormat('zh-CN');
const unavailable = {
  playback_not_authorized: '此直播间当前没有语音播报授权。',
  voice_unavailable: '工作区的默认音色未设置或不可用。',
  voice_provider_unavailable: '当前默认音色供应商还没有接入合成服务，请切换已配置的音色。',
};
const contentNames = { faq: '常用回复', narration: '讲解短句' };
const resultCounts = ['pending', 'stored', 'cached', 'stale', 'failed'];
const preparationWaitDeadlineMs = 40_000;
const readinessReadDeadlineMs = 15_000;
const attemptsByAccount = new WeakMap();

function preparedCount(group, name, unit) {
  if (!group.published) return `暂无已发布的${name}`;
  return `已准备 ${counts.format(group.prepared)} / 已发布 ${counts.format(group.published)} ${unit}`;
}

function preparationError(error) {
  if (error.name === 'TimeoutError') return '等待本批结果超时。可继续查询同一批结果。';
  if (error.code === 'voice_provider_unavailable') return '当前音色供应商还没有接入合成服务，请切换已配置的音色后重试。';
  if (error.status === 403 || error.status === 409) return '播报授权或共享配置已变化，请重新确认。';
  if (error.status === 429) return '准备请求过于频繁或已有批次在处理，请稍后查询或重试本批。';
  if (error.code === 'audio_preparation_unconfigured') return '语音服务暂不可用，请等待服务恢复后重新确认。';
  if (error.status === 404 || error.status === 405) return '当前房间不可用，或服务暂不支持准备音频。请刷新音频状态。';
  return '暂时无法确认本批结果。可以用原请求查询，避免重复提交。';
}

export function audioReadinessPanel(api, getRoom, refreshScope, signal, getSettingsRevision, account) {
  const refresh = button('刷新音频状态', () => load(undefined, true), 'btn-small');
  const body = el('div', { class: 'surface-body stack' });
  const element = panel('音频准备状态', '跟随常用回复的直播间筛选，未筛选时显示默认直播间。', body, refresh);
  element.id = 'audio-readiness';
  element.tabIndex = -1;
  const attempts = attemptsByAccount.get(account) || new Map();
  attemptsByAccount.set(account, attempts);
  let sequence = 0;
  let snapshot = null;
  let invalidateDialog;

  function confirmPreparation(room, data, kind, attemptKey) {
    if (snapshot !== data || signal.aborted) return;
    const { settings_revision: revision, batch_limit: limit } = data.preparation;
    const name = contentNames[kind];
    const feedback = el('div', { class: 'stack', 'aria-live': 'polite' });
    const submit = button('确认准备', perform, 'btn-primary');
    const close = button('返回', closeDialog);
    const view = el('div', { class: 'stack' },
      facts([['直播间', room.label || room.room_key], ['已保存的默认音色', data.voice_label]]),
      el('p', {}, `本批最多准备 ${limit} 条${name}所需的音频，可能调用语音服务。生成的音频保存在本房间的准备缓存中。`),
      feedback, el('div', { class: 'actions' }, close, submit));
    let attempt = attempts.get(attemptKey);
    let request;
    let retryTimer;
    let done = false;
    let disposed = false;

    showDialog(`准备${name}音频`, view);
    const dialog = view.closest('dialog');
    const isOpen = () => dialog.open && view.isConnected && !signal.aborted;
    const scopeMatches = () => getRoom()?.id === room.id && getRoom()?.authorized &&
      getSettingsRevision() <= revision && (!snapshot ||
        (snapshot.room_id === room.id && snapshot.preparation?.status === 'available' &&
          snapshot.preparation.settings_revision === revision));
    const observer = new MutationObserver(cleanupIfDetached);
    observer.observe(view.parentNode, { childList: true });
    dialog.addEventListener('close', cleanupIfDetached);
    signal.addEventListener('abort', cleanupIfDetached, { once: true });
    invalidateDialog = checkScope;
    if (attempt) feedback.append(notice(attempt.rejected
      ? '上一请求暂未开始。可以稍后重试本批准备。'
      : '此房间已有一批请求待核对。可以查询该批结果。'));
    updateAction();

    function cleanupIfDetached() {
      if (isOpen() || disposed) return;
      disposed = true;
      clearTimeout(retryTimer);
      request?.abort();
      observer.disconnect();
      dialog.removeEventListener('close', cleanupIfDetached);
      signal.removeEventListener('abort', cleanupIfDetached);
      if (invalidateDialog === checkScope) invalidateDialog = null;
    }

    function checkScope() {
      if (!isOpen()) { cleanupIfDetached(); return; }
      if (done || scopeMatches()) return;
      request?.abort();
      done = true;
      feedback.replaceChildren(notice('当前房间或默认音色已变更，请关闭后重新确认。', 'notice warning'));
      updateAction();
    }

    function updateAction() {
      clearTimeout(retryTimer);
      const wait = Math.max(0, (attempt?.retryAt ?? 0) - Date.now());
      submit.hidden = done;
      submit.disabled = Boolean(request) || wait > 0;
      submit.textContent = !attempt ? '确认准备' : attempt.rejected ? '重试本批准备' : '查询本批结果';
      if (!done && wait > 0) retryTimer = setTimeout(updateAction, wait);
    }

    function delayRetry(seconds) {
      const wait = Number.isSafeInteger(seconds) && seconds > 0 ? Math.min(seconds, 120) : 0;
      attempt.retryAt = Date.now() + wait * 1000;
    }

    async function perform() {
      if (!isOpen() || request || done || submit.disabled) return;
      if (!scopeMatches()) { checkScope(); return; }
      if (!snapshot && !attempt) {
        feedback.replaceChildren(notice('正在刷新音频准备状态，请稍后确认。'));
        return;
      }
      if (!attempt) {
        attempt = { key: idempotencyKey() };
        attempts.set(attemptKey, attempt);
      }
      attempt.rejected = false;
      const controller = new AbortController();
      request = controller;
      updateAction();
      feedback.replaceChildren(notice('正在准备音频并查询本批结果…'));
      const current = () => request === controller && isOpen() && !done && scopeMatches();
      const requestSignal = AbortSignal.any([signal, controller.signal, AbortSignal.timeout(preparationWaitDeadlineMs)]);
      try {
        const { data: result } = await api(`/rooms/${encodeURIComponent(room.id)}/audio-preparation`, {
          method: 'POST', body: { kind, settings_revision: revision },
          headers: { 'Idempotency-Key': attempt.key }, signal: requestSignal,
        });
        requestSignal.throwIfAborted();
        if (!current()) return;
        if (result?.room_id !== room.id || result.kind !== kind ||
            !['running', 'completed', 'expired'].includes(result.status) ||
            !['fixture', 'provider'].includes(result.source) ||
            resultCounts.some((key) => !Number.isSafeInteger(result[key]) || result[key] < 0) ||
            (Object.hasOwn(result, 'quota_exhausted') &&
              (!Number.isSafeInteger(result.quota_exhausted) || result.quota_exhausted < 0))) {
          throw new Error('Unexpected audio preparation response');
        }
        if (result.status === 'running') {
          delayRetry(result.retry_after_seconds);
          feedback.replaceChildren(notice('本批仍在准备。稍后可查询同一批结果。'));
          return;
        }
        attempts.delete(attemptKey);
        done = true;
        if (result.status === 'expired') {
          feedback.replaceChildren(notice('本批结果已过期。请核对刷新后的音频状态。', 'notice warning'));
        } else {
          feedback.replaceChildren(
            notice(result.source === 'fixture' ? '本批已结束 · 本地联调' : '本批已结束 · 语音合成服务'),
            facts([['本批待准备', result.pending], ['实际新准备', result.stored], ['已有有效音频', result.cached],
              ['内容或配置变更', result.stale], ['准备失败', result.failed],
              ...(result.quota_exhausted > 0 ? [['MiniMax 额度用尽，未准备', result.quota_exhausted]] : [])]));
        }
        load(room.id);
      } catch (failure) {
        const error = requestSignal.reason ?? failure;
        if (!current() || error.name === 'AbortError') return;
        feedback.replaceChildren(notice(preparationError(error), 'inline-error'));
        if ([403, 404, 405, 409].includes(error.status) ||
            ['audio_preparation_unconfigured', 'voice_provider_unavailable'].includes(error.code)) {
          attempts.delete(attemptKey);
          done = true;
          load(room.id);
        } else if (error.status === 429) {
          attempt.rejected = true;
          delayRetry(error.details?.retry_after_seconds);
        }
      } finally {
        request = null;
        if (isOpen()) updateAction();
      }
    }
  }

  async function load(changedRoomId, refreshSavedScope = false) {
    if (changedRoomId && changedRoomId !== getRoom()?.id) return;
    const current = ++sequence;
    const isCurrent = () => sequence === current && body.isConnected && !signal.aborted;
    snapshot = null;
    invalidateDialog?.();
    refresh.disabled = true;
    body.replaceChildren(empty('正在读取音频准备状态…'));
    const readSignal = AbortSignal.any([signal, AbortSignal.timeout(readinessReadDeadlineMs)]);
    try {
      if (refreshSavedScope) await refreshScope(isCurrent, readSignal);
      if (!isCurrent()) return;
      const room = getRoom();
      if (!room) {
        body.replaceChildren(empty('请在常用回复中选择直播间，或设置默认直播间。'));
        return;
      }
      body.replaceChildren(empty(`正在读取「${room.label || room.room_key}」的音频准备状态…`));
      const { data } = await api(`/rooms/${encodeURIComponent(room.id)}/audio-readiness`, { signal: readSignal });
      if (!isCurrent() || getRoom()?.id !== room.id) return;
      if (data?.room_id !== room.id || (data.status !== 'available' && !Object.hasOwn(unavailable, data.status))) {
        throw new Error('Unexpected audio readiness response');
      }
      snapshot = data;
      invalidateDialog?.();
      const fields = [['直播间', room.label || room.room_key]];
      if (data.voice_label) {
        const provider = data.voice_provider === 'aliyun_cosyvoice' ? '阿里云 CosyVoice' : data.voice_provider === 'minimax' ? 'MiniMax' : data.voice_provider;
        fields.push(['默认音色', `${data.voice_label}${provider ? ` · ${provider}` : ''}${data.voice_model ? ` · ${data.voice_model}` : ''}`]);
      }
      if (data.status === 'available') {
        fields.push(['常用回复', preparedCount(data.faq, '常用回复', '条')],
          ['讲解短句', preparedCount(data.narration, '讲解短句', '句')]);
      }
      fields.push(['快照时间', `${datetime(data.as_of)} · 北京时间`]);
      body.replaceChildren(facts(fields));
      if (data.status !== 'available') body.append(notice(unavailable[data.status], 'notice warning'));
      const preparation = data.preparation;
      if (data.status === 'available' && preparation?.status === 'tts_unconfigured') {
        body.append(notice('语音服务暂未配置，当前只能查看准备状态。', 'notice warning'));
      }
      if (room.authorized && data.status === 'available' && preparation?.status === 'available' &&
          Number.isSafeInteger(preparation.settings_revision) && preparation.batch_limit === 3) {
        const actions = Object.entries(contentNames).flatMap(([kind, name]) => {
          const key = JSON.stringify([room.id, preparation.settings_revision, kind]);
          const pending = attempts.get(key);
          const label = pending ? (pending.rejected ? `重试准备${name}音频` : `查询${name}准备结果`) : `准备${name}音频`;
          return pending || data[kind].prepared < data[kind].published
            ? [button(label, () => confirmPreparation(room, data, kind, key), 'btn-small')] : [];
        });
        if (actions.length) body.append(el('div', { class: 'actions' }, actions));
      }
    } catch (error) {
      if (isCurrent() && error.name !== 'AbortError') {
        const feedback = error.name === 'TimeoutError' ? '读取音频准备状态超时，请刷新重试。' : '暂时无法读取音频准备状态，请刷新重试。';
        body.replaceChildren(notice(feedback, 'inline-error'));
      }
    } finally {
      if (isCurrent()) refresh.disabled = false;
    }
  }

  return { load, element };
}
