import { el, button, panel, facts, empty, notice, datetime } from './ui.js';

const counts = new Intl.NumberFormat('zh-CN');
const unavailable = {
  playback_not_authorized: '此直播间当前没有语音播报授权。',
  voice_unavailable: '工作区的默认音色未设置或不可用。',
};

function preparedCount(group, name, unit) {
  if (!group.published) return `暂无已发布的${name}`;
  return `已准备 ${counts.format(group.prepared)} / 已发布 ${counts.format(group.published)} ${unit}`;
}

export function audioReadinessPanel(api, getRoom, refreshScope) {
  const refresh = button('刷新音频状态', () => load(undefined, true), 'btn-small');
  const body = el('div', { class: 'surface-body stack' });
  let sequence = 0;

  async function load(changedRoomId, refreshSavedScope = false) {
    if (changedRoomId && changedRoomId !== getRoom()?.id) return;
    const current = ++sequence;
    const isCurrent = () => sequence === current && body.isConnected;
    refresh.disabled = true;
    body.replaceChildren(empty('正在读取音频准备状态…'));
    try {
      if (refreshSavedScope) await refreshScope(isCurrent);
      if (!isCurrent()) return;
      const room = getRoom();
      if (!room) {
        body.replaceChildren(empty('请在常用回复中选择直播间，或设置默认直播间。'));
        return;
      }
      body.replaceChildren(empty(`正在读取「${room.label || room.room_key}」的音频准备状态…`));
      const { data } = await api(`/rooms/${encodeURIComponent(room.id)}/audio-readiness`);
      if (!isCurrent() || getRoom()?.id !== room.id) return;
      if (data?.room_id !== room.id || (data.status !== 'available' && !Object.hasOwn(unavailable, data.status))) {
        throw new Error('Unexpected audio readiness response');
      }
      const fields = [['直播间', room.label || room.room_key]];
      if (data.status === 'available') {
        fields.push(['默认音色', data.voice_label], ['常用回复', preparedCount(data.faq, '常用回复', '条')],
          ['讲解短句', preparedCount(data.narration, '讲解短句', '句')]);
      }
      fields.push(['快照时间', `${datetime(data.as_of)} · 北京时间`]);
      body.replaceChildren(facts(fields));
      if (data.status !== 'available') body.append(notice(unavailable[data.status], 'notice warning'));
    } catch (error) {
      if (isCurrent() && error.name !== 'AbortError') {
        body.replaceChildren(notice('暂时无法读取音频准备状态，请刷新重试。', 'inline-error'));
      }
    } finally {
      if (isCurrent()) refresh.disabled = false;
    }
  }

  return { load, element: panel('音频准备状态', '跟随常用回复的直播间筛选，未筛选时显示默认直播间。', body, refresh) };
}
