import { idempotencyKey, readCursorPages } from './api.js';
import { audioReadinessPanel } from './audio-readiness.js';
import { authorizationLimitLabel, authorizationTime, showAuthorizationPlan } from './authorization-plan.js';
import { deviceStatusPanel } from './device-status.js';
import { knowledgePanel } from './knowledge.js';
import { narrationPanel } from './narration.js';
import { providerUsagePanel } from './provider-usage.js';
import { showReplyEvaluation, showReplyPreview } from './reply-preview.js';
import { showSourceCheck } from './source-check.js';
import { voicePreview } from './voice-preview.js';
import { el, button, field, options, heading, panel, table, facts, empty, notice, errorArea, run, datetime, validityDay, pill, showDialog, closeDialog, message, query } from './ui.js';

function saveButton(label) { return el('button', { type: 'submit', class: 'btn btn-primary' }, label); }

const modelModes = [['off', '关闭'], ['observe', '观察（仅记录候选）'], ['assist', '辅助（可采用一条已审核资料）']];
const agentProviders = [['none', '仅使用已审核回复'], ['bailian', '百炼智能体']];
const agentFallbackModes = [['faq', '回退到已审核回复'], ['handoff', '转人工处理']];
const voiceProviderLabels = { minimax: 'MiniMax', aliyun_cosyvoice: '阿里云 CosyVoice' };

function roomAuthorization(room) {
  if (!room.authorized) return pill('expired', '授权不可用');
  const authorized = pill('active', '已授权');
  if (room.allow_playback === undefined && room.authorization_window === undefined) {
    return el('div', {}, authorized, el('div', { class: 'muted small' }, '暂未返回权限和有效期'));
  }
  const mode = typeof room.allow_playback === 'boolean'
    ? (room.allow_playback ? '可值守播报' : '仅影子观察') : '播报权限未确认';
  const authorization = room.authorization_window;
  const cutoff = authorizationTime(authorization?.effective_valid_until);
  const factor = authorizationLimitLabel(authorization?.limiting_factor);
  return el('div', {}, authorized, el('div', { class: 'small' }, mode),
    el('div', { class: 'muted small' }, cutoff
      ? ['授权截止 ', cutoff, '（北京时间）']
      : '有效期未确认'),
    cutoff && factor && el('div', { class: 'muted small' }, factor));
}

function settingsValue(data, key) {
  if (data[key] != null) return data[key];
  if (key === 'reply_model_mode') return 'off';
  if (key === 'agent_provider') return 'none';
  if (key === 'agent_fallback_mode') return 'faq';
  return '';
}

function selectedOption(control, value) {
  return control.options ? Array.from(control.options).find((option) => option.value === value && !option.disabled)?.text : value;
}

function voiceProfiles(response) {
  if (!Array.isArray(response?.data?.items)) throw new Error('音色列表响应格式有误，请重新刷新音色。');
  return response.data.items;
}

async function readBoundRooms(api, signal) {
  const rooms = [];
  for await (const page of readCursorPages(api, '/rooms', signal)) rooms.push(...page);
  return rooms;
}

async function readSettingsAndRooms(api, signal) {
  const requestSignal = AbortSignal.any([signal, AbortSignal.timeout(15_000)]);
  try {
    return await Promise.all([api('/settings', { signal: requestSignal }), readBoundRooms(api, requestSignal)]);
  } catch (error) {
    throw requestSignal.reason ?? error;
  }
}

async function readEligibleRooms(api, { cursor, limit, signal }) {
  const { data } = await api(`/rooms/eligible${query({ cursor, limit })}`, { signal });
  if (!Array.isArray(data?.items) || data.items.some((room) => typeof room?.room_key !== 'string' || !room.room_key)
      || (data.next_cursor != null && (typeof data.next_cursor !== 'string' || !data.next_cursor || !data.items.length))) {
    throw new Error('房间授权列表返回异常，请重试。');
  }
  return data;
}

function showRoomForm(api, onCreated, { selectSingle, preferDefault, signal }) {
  if (signal.aborted) return;
  const identifier = el('select', { name: 'room_key', required: true });
  const label = el('input', { name: 'label', maxlength: '100' });
  const submit = saveButton(preferDefault ? '添加并设为默认' : '添加直播间');
  const error = errorArea();
  const listStatus = el('div', { class: 'stack' });
  const form = el('form', { class: 'form' }, field('选择已授权直播间', identifier), listStatus,
    field('显示名称（选填）', label, '留空时使用直播间标识。'),
    preferDefault && el('p', { class: 'muted small' }, '未设置默认直播间时用作下一场。其他终端已保存的默认房间会保留。'),
    error, submit);
  const eligible = new Map();
  const isOpen = () => !signal.aborted && form.isConnected && form.closest('dialog')?.open;
  let eligibleRequest;
  let firstPageShown = false;
  let selectionToRestore = '';
  let submitting = false;
  let fingerprint, key;

  function updateControls() {
    identifier.disabled = Boolean(eligibleRequest) || submitting || !eligible.size;
    label.disabled = submitting;
    submit.disabled = identifier.disabled || !eligible.has(identifier.value);
    const listAction = listStatus.querySelector('button');
    if (listAction) listAction.disabled = submitting;
  }

  function drawChoices(selected = identifier.value) {
    const choices = Array.from(eligible.values(), (room) => {
      const use = room.allow_playback ? '可播报' : '仅观察';
      const expiry = room.valid_until && validityDay(room.valid_until);
      return [room.room_key, `${room.room_key} · ${use}${expiry ? ` · 有效至 ${expiry}` : ''}`];
    });
    identifier.replaceChildren(...options([['', '请选择直播间', true], ...choices],
      eligible.has(selected) ? selected : ''));
  }

  function displayPage(data, first, selected = identifier.value) {
    for (const room of data.items) eligible.set(room.room_key, room);
    const preferred = first && !firstPageShown && selectSingle && eligible.size === 1 && !data.next_cursor
      ? eligible.keys().next().value : selected;
    firstPageShown = true;
    selectionToRestore = data.next_cursor && !eligible.has(preferred) ? preferred : '';
    drawChoices(preferred);
    listStatus.replaceChildren();
    if (!eligible.size) listStatus.append(empty('没有可添加的授权直播间。可以联系平台管理员核对房间授权。'));
    if (data.next_cursor) listStatus.append(button('加载更多直播间', () => loadEligible(data.next_cursor), 'btn-small'));
    updateControls();
  }

  async function loadEligible(cursor, selected = identifier.value || selectionToRestore) {
    if (eligibleRequest || !isOpen()) return;
    const controller = new AbortController();
    eligibleRequest = controller;
    const current = () => eligibleRequest === controller && isOpen();
    if (!cursor) { eligible.clear(); drawChoices(); }
    updateControls();
    listStatus.replaceChildren(notice('正在读取已授权直播间…'));
    try {
      const data = await readEligibleRooms(api, { cursor, limit: 30, signal: controller.signal });
      if (current()) displayPage(data, !cursor, selected);
    } catch (failure) {
      if (failure.name !== 'AbortError' && current()) {
        listStatus.replaceChildren(notice(message(failure), 'inline-error'),
          button('重试读取直播间', () => loadEligible(cursor, selected), 'btn-small'));
      }
    } finally {
      if (eligibleRequest === controller) {
        eligibleRequest = null;
        if (isOpen()) updateControls();
      }
    }
  }

  identifier.addEventListener('change', () => {
    selectionToRestore = '';
    updateControls();
  });
  form.addEventListener('submit', (event) => {
    event.preventDefault();
    run(submit, error, async () => {
      const roomKey = identifier.value;
      if (!eligible.has(roomKey)) throw new Error('请选择直播间。');
      const body = { room_key: roomKey, label: label.value.trim() || roomKey };
      if (preferDefault) body.prefer_as_default = true;
      submitting = true;
      updateControls();
      try {
        const next = JSON.stringify(body);
        if (next !== fingerprint) { fingerprint = next; key = idempotencyKey(); }
        await api('/rooms', { method: 'POST', body, headers: { 'Idempotency-Key': key } });
        if (isOpen()) closeDialog();
        await onCreated();
      } catch (failure) {
        if (failure.code === 'room_authorization_required' || failure.code === 'room_already_added') {
          await loadEligible();
          await onCreated();
        }
        throw failure;
      } finally { submitting = false; }
    }).finally(updateControls);
  });
  showDialog('添加授权直播间', form);
  const dialog = form.closest('dialog');
  const observer = new MutationObserver(disposeRead);
  observer.observe(form.parentNode, { childList: true });
  dialog.addEventListener('close', disposeRead);
  signal.addEventListener('abort', disposeRead, { once: true });
  loadEligible();

  function disposeRead() {
    if (isOpen()) return;
    eligibleRequest?.abort();
    eligibleRequest = null;
    observer.disconnect();
    dialog.removeEventListener('close', disposeRead);
    signal.removeEventListener('abort', disposeRead);
  }
}

export async function renderSettings(container, api, user, signal, { faqId, audioRoomId } = {}) {
  const [settingsAnswer, initialRooms] = await readSettingsAndRooms(api, signal).catch((error) => {
    if (error.name === 'TimeoutError') throw new Error('读取直播配置超时，请重新加载。');
    throw error;
  });
  if (signal.aborted || !container.isConnected) return;
  let settings = settingsAnswer.data;
  let etag = settingsAnswer.etag;
  let rooms = initialRooms;
  let roomRequest;
  let firstRoomRequest;
  let roomRevision = 0;
  let voices = null;
  let linkedRoomId = audioRoomId;
  const version = notice('');
  const roomList = el('div');
  const firstRoomStatus = el('div', { class: 'stack' });
  const roomFeedback = errorArea();
  const roomRefresh = button('刷新房间授权', reloadRooms, 'btn-small');
  const voiceError = errorArea();
  const voicePending = el('p', { class: 'muted small', role: 'status', hidden: true }, '正在读取音色列表…');
  const voiceFeedback = el('p', { class: 'muted small', role: 'status', hidden: true });
  const emptyVoiceHint = '请联系管理员录入或启用音色，然后点击「刷新音色」。';
  const noVoices = notice(`当前暂无可用音色。${emptyVoiceHint}`, 'notice warning');
  const voiceRefresh = button('刷新音色', () => reloadVoices(), 'btn-small');
  roomFeedback.setAttribute('role', 'status');
  const settingRoom = el('select', { name: 'default_room_id' });
  const settingVoice = el('select', { name: 'voice_profile_id' });
  const audition = voicePreview(api, settingVoice, signal);
  const modelMode = el('select', { name: 'reply_model_mode' }, options(modelModes, settingsValue(settings, 'reply_model_mode')));
  const agentProvider = el('select', { name: 'agent_provider' }, options(agentProviders, settingsValue(settings, 'agent_provider')));
  const agentAppId = el('input', { name: 'agent_app_id', value: settingsValue(settings, 'agent_app_id'), autocomplete: 'off', spellcheck: 'false', maxlength: '80', placeholder: '百炼应用 ID' });
  const agentFallback = el('select', { name: 'agent_fallback_mode' }, options(agentFallbackModes, settingsValue(settings, 'agent_fallback_mode')));
  const settingsFields = new Map();
  const roomForm = saveSetting('默认直播间', '保存默认房间', settingRoom, 'default_room_id');
  const voiceForm = saveSetting('默认音色', '保存音色', settingVoice, 'voice_profile_id');
  const modelForm = saveSetting('模型模式', '保存模型模式', modelMode, 'reply_model_mode');
  const agentProviderForm = saveSetting('智能体供应商', '保存供应商', agentProvider, 'agent_provider');
  const agentAppIdForm = saveSetting('百炼应用 ID（启用前先保存）', '保存应用 ID', agentAppId, 'agent_app_id');
  const agentFallbackForm = saveSetting('失败回退', '保存回退方式', agentFallback, 'agent_fallback_mode');
  agentProvider.addEventListener('change', updateAgentVisibility, { signal });
  const chooseRoom = el('select', { 'aria-label': '按直播间筛选常用回复' });
  const replyPreview = button('回复试算', () =>
    showReplyPreview(api, rooms, chooseRoom.value || settings.default_room_id, signal), 'btn-small');
  const replyEvaluation = button('批量试算', () =>
    showReplyEvaluation(api, rooms, chooseRoom.value || settings.default_room_id, signal), 'btn-small');
  const roomOptions = () => rooms.filter((room) => room.authorized).map((room) => [room.id, room.label || room.room_key]);
  const linkedRoom = () => rooms.find((room) => room.id === linkedRoomId && room.authorized);
  const knowledge = knowledgePanel(api, () => rooms, () => settings.default_room_id);
  const readiness = audioReadinessPanel(api,
    () => linkedRoomId ? linkedRoom() : rooms.find((room) => room.id === (chooseRoom.value || settings.default_room_id)),
    refreshReadinessScope, signal, () => settings.revision, user);
  const linkNotice = notice('此链接中的直播间当前未绑定或无有效授权。请刷新房间授权，或在常用回复中选择其他房间。', 'notice warning');
  readiness.element.prepend(linkNotice);
  const narration = narrationPanel(api, () => rooms, () => settings.default_room_id, readiness.load);

  function updateVersion() {
    version.replaceChildren(el('strong', {}, `配置版本 ${settings.revision}`), ' · 最近更新 ', datetime(settings.updated_at));
  }

  function updateSettingDraft(setting, draft) {
    setting.draft = draft;
    setting.acknowledgedDraft = undefined;
    if (draft === undefined) setting.hasConflict = false;
    setting.feedback.hidden = true;
  }

  function applySettings({ data, etag: nextTag }, { refreshReadiness = true, syncDefaultRoom = true, syncDefaultVoice = true, savedKey } = {}) {
    if (data.revision < settings.revision) return;
    const previous = settings;
    const previousVoice = settingVoice.value;
    settings = data;
    etag = nextTag;
    for (const [key, setting] of settingsFields) {
      const { control } = setting;
      const savedValue = settingsValue(settings, key);
      const changed = savedValue !== settingsValue(previous, key);
      if (setting.draft === savedValue) updateSettingDraft(setting, undefined);
      else if (setting.draft !== undefined && (changed || key === savedKey)) {
        updateSettingDraft(setting, setting.draft);
        setting.hasConflict = key !== savedKey;
      }
      if (key === 'default_room_id' && !syncDefaultRoom) continue;
      if (key === 'voice_profile_id' && !syncDefaultVoice) continue;
      if (!changed) continue;
      const value = setting.draft ?? savedValue;
      if (value && control.options && !Array.from(control.options).some((option) => option.value === value)) {
        control.append(el('option', { value, disabled: true }, '生效选项已变更，请刷新列表'));
      }
      control.value = value;
    }
    if (settingVoice.value !== previousVoice) audition.reset();
    updateVoiceVisibility();
    updateVersion();
    if (refreshReadiness && (previous.voice_profile_id !== settings.voice_profile_id ||
        (!chooseRoom.value && previous.default_room_id !== settings.default_room_id))) readiness.load();
  }

  async function refreshReadinessScope(isCurrent, readSignal) {
    if (chooseRoom.value || roomRequest) return;
    const revision = roomRevision;
    const latest = await api('/settings', { signal: readSignal });
    const stillRelevant = () => isCurrent() && !chooseRoom.value && revision === roomRevision && latest.data.revision >= settings.revision;
    if (!stillRelevant()) return;
    const roomId = latest.data.default_room_id;
    if (roomId && !rooms.some((room) => room.id === roomId)) {
      const currentRooms = await readBoundRooms(api, readSignal);
      if (!stillRelevant()) return;
      applyRoomScope(currentRooms, latest);
      loadRoomPanels();
    } else applySettings(latest, { refreshReadiness: false });
  }

  function refreshRoomControls(selectedRoom = settings.default_room_id) {
    const linked = linkedRoom();
    const filtered = linkedRoomId ? linked?.id ?? '' : chooseRoom.value;
    settingRoom.replaceChildren(...options([['', '未设置'], ...roomOptions()], selectedRoom ?? ''));
    chooseRoom.replaceChildren(...options([['', '全部房间'], ...roomOptions()], filtered));
    linkNotice.hidden = !linkedRoomId || Boolean(linked);
    replyPreview.disabled = replyEvaluation.disabled = !rooms.some((room) => room.authorized);
    if (rooms.length) {
      roomList.replaceChildren(table(['直播间', '授权', '操作'], rooms.map((room) => [room.label || room.room_key,
        roomAuthorization(room),
        room.authorized ? el('div', { class: 'actions' },
          el('button', { type: 'button', class: 'btn btn-small',
            'aria-label': `检查弹幕接入 ${room.label || room.room_key}`, onclick: () => showSourceCheck(api, room, signal) }, '检查弹幕接入'),
          el('button', { type: 'button', class: 'btn btn-small',
            'aria-label': `检查授权时长 ${room.label || room.room_key}`, onclick: () => showAuthorizationPlan(api, room, signal) }, '检查授权时长')) : null])));
    } else roomList.replaceChildren();
  }

  async function loadFirstRoom() {
    firstRoomRequest?.abort();
    firstRoomRequest = null;
    firstRoomStatus.replaceChildren();
    if (signal.aborted || !firstRoomStatus.isConnected || rooms.some((room) => room.authorized)) return;
    const controller = new AbortController();
    firstRoomRequest = controller;
    const current = () => firstRoomRequest === controller && !signal.aborted && firstRoomStatus.isConnected;
    firstRoomStatus.replaceChildren(notice('正在核对是否有可添加的授权直播间…'));
    try {
      const data = await readEligibleRooms(api, { limit: 2, signal: controller.signal });
      if (!current()) return;
      firstRoomStatus.replaceChildren(data.items.length
        ? notice('已有获准直播间待添加。点击「添加直播间」继续。')
        : empty('尚无可添加的授权直播间。请联系平台管理员核对房间授权。'));
    } catch (failure) {
      if (current() && failure.name !== 'AbortError') {
        firstRoomStatus.replaceChildren(notice('暂时无法核对房间授权。', 'inline-error'),
          el('div', { class: 'actions' }, button('重试读取房间授权', loadFirstRoom, 'btn-small')));
      }
    } finally {
      if (firstRoomRequest === controller) firstRoomRequest = null;
    }
  }

  function openRoomPicker() {
    showRoomForm(api, reloadRooms, {
      selectSingle: !rooms.some((room) => room.authorized), preferDefault: settings.default_room_id === null, signal,
    });
  }

  function updateVoiceVisibility() {
    const available = Boolean(voices?.length);
    noVoices.hidden = voices === null || available;
    voiceForm.hidden = voices === null || !available && !settings.voice_profile_id;
    audition.element.hidden = !available;
  }

  function updateAgentVisibility() {
    const enabled = agentProvider.value === 'bailian';
    agentFallbackForm.hidden = !enabled;
  }

  function refreshVoiceControl(selected = settings.voice_profile_id) {
    settingVoice.replaceChildren(...options([['', '未设置'], ...(voices ?? []).map((voice) => [
      voice.id, `${voice.label}${voice.provider ? ` · ${voiceProviderLabels[voice.provider] || voice.provider}` : ''}`,
    ])], selected ?? ''));
    audition.reset();
    updateVoiceVisibility();
  }

  function reloadVoices(refreshSettings = true) {
    return run(voiceRefresh, voiceError, async () => {
      voiceFeedback.hidden = true;
      voicePending.hidden = false;
      const requestSignal = AbortSignal.any([signal, AbortSignal.timeout(15_000)]);
      try {
        const [answer, latest] = await Promise.all([api('/voice-profiles', { signal: requestSignal }),
          refreshSettings ? api('/settings', { signal: requestSignal }) : null]);
        if (signal.aborted || !container.isConnected) return;
        const previousDefault = settings.voice_profile_id;
        const voiceSetting = settingsFields.get('voice_profile_id');
        voices = voiceProfiles(answer);
        noVoices.textContent = `当前暂无可用音色。${emptyVoiceHint}`;
        const invalidDraft = Boolean(voiceSetting.draft && !voices.some((voice) => voice.id === voiceSetting.draft));
        if (invalidDraft) updateSettingDraft(voiceSetting, undefined);
        if (latest) applySettings(latest, { refreshReadiness: false, syncDefaultVoice: false });
        refreshVoiceControl(voiceSetting.draft ?? settings.voice_profile_id);
        const defaultCleared = previousDefault && !settings.voice_profile_id;
        voiceFeedback.textContent = defaultCleared
          ? '原默认音色已清空。保存可用音色后，到 Android 手动恢复需要继续的场次。'
          : invalidDraft ? '原音色选择已不可用。' : '音色列表已更新。';
        voiceFeedback.hidden = !refreshSettings || !voices.length && !defaultCleared && !invalidDraft;
        if (latest) readiness.load();
      } catch (error) {
        if (signal.aborted || !container.isConnected) return;
        const reason = error.name === 'TimeoutError' ? '请求超时，请重试。' : message(error);
        if (voices?.length === 0) noVoices.textContent = `上次读取时暂无可用音色。${emptyVoiceHint}`;
        const snapshot = voices === null ? '' : '仍显示上次读取的音色结果。';
        throw new Error(`音色列表暂时无法读取。${snapshot}${reason}`);
      } finally {
        voicePending.hidden = true;
      }
    });
  }

  function saveSetting(label, buttonLabel, control, key) {
    const submit = saveButton(buttonLabel);
    const feedback = errorArea();
    const setting = { control, submit, feedback, draft: undefined, hasConflict: false, acknowledgedDraft: undefined };
    settingsFields.set(key, setting);
    const form = el('form', { class: 'form' }, field(label, control), feedback, submit);
    const conflictMessage = () => {
      const published = selectedOption(control, settingsValue(settings, key));
      const current = published ? `当前${label}为「${published}」。` : `请刷新列表查看当前${label}。`;
      const next = setting.draft !== undefined ? '本次选择已保留。核对后可再次保存。' : '';
      return new Error(`配置已在另一端更新。${current}${next}`);
    };
    control.addEventListener('change', () => {
      updateSettingDraft(setting, control.value === settingsValue(settings, key) ? undefined : control.value);
    }, { signal });
    form.addEventListener('submit', (event) => {
      event.preventDefault();
      if (submit.disabled || form.hidden) return;
      const others = Array.from(settingsFields.values()).filter((entry) => entry !== setting);
      for (const entry of others) entry.submit.disabled = true;
      run(submit, feedback, async () => {
        const value = setting.draft;
        if (value === undefined) return;
        if (setting.hasConflict && setting.acknowledgedDraft !== value) {
          setting.acknowledgedDraft = value;
          throw conflictMessage();
        }
        if (!etag) throw new Error('缺少配置版本，请重新加载页面。');
        try {
          applySettings(await api('/settings', { method: 'PATCH', body: { [key]: value || null }, headers: { 'If-Match': etag } }), { savedKey: key });
          if (key === 'voice_profile_id') {
            voiceFeedback.textContent = settings.voice_profile_id ? '默认音色已保存。' : '已清空默认音色。';
            voiceFeedback.hidden = false;
          }
        } catch (error) {
          if (key === 'voice_profile_id' && error.code === 'voice_unavailable') throw new Error('此音色当前不可用，请刷新音色列表后重新选择。');
          if (error.status !== 412) throw error;
          applySettings(await api('/settings'));
          if (setting.draft !== undefined) {
            setting.hasConflict = true;
            setting.acknowledgedDraft = setting.draft === value ? value : undefined;
          }
          throw conflictMessage();
        }
      }).finally(() => { for (const entry of others) entry.submit.disabled = false; });
    });
    return form;
  }

  function applyRoomScope(nextRooms, latest) {
    const roomSetting = settingsFields.get('default_room_id');
    const previousFilter = chooseRoom.value;
    rooms = nextRooms;
    const invalidDraft = Boolean(roomSetting.draft && !rooms.some((room) => room.id === roomSetting.draft && room.authorized));
    if (invalidDraft) updateSettingDraft(roomSetting, undefined);
    applySettings(latest, { refreshReadiness: false, syncDefaultRoom: false });
    refreshRoomControls(roomSetting.draft ?? settings.default_room_id);
    knowledge.updateRooms();
    narration.updateRooms();
    return invalidDraft || Boolean(previousFilter && !chooseRoom.value);
  }

  function loadRoomPanels() {
    return Promise.allSettled([loadFaq(), knowledge.load(), narration.load(), loadFirstRoom()]);
  }

  async function reloadRooms() {
    if (signal.aborted || !container.isConnected) return;
    roomRequest?.abort();
    const controller = new AbortController();
    roomRequest = controller;
    roomRevision += 1;
    const current = () => roomRequest === controller && !signal.aborted && container.isConnected;
    roomRefresh.disabled = true;
    roomFeedback.textContent = '正在刷新房间授权…';
    roomFeedback.className = 'muted';
    roomFeedback.hidden = false;
    try {
      const [latest, nextRooms] = await readSettingsAndRooms(api, controller.signal);
      if (!current()) return;
      const cleared = applyRoomScope(nextRooms, latest);
      roomFeedback.textContent = cleared ? '房间授权已更新。已调整失效的房间选择。' : '房间授权已更新。';
      roomFeedback.className = 'notice';
    } catch (error) {
      if (current() && error.name !== 'AbortError') {
        roomFeedback.textContent = error.name === 'TimeoutError'
          ? '刷新房间授权超时。仍显示上次读取的房间，请重试。'
          : `刷新房间授权失败，仍显示上次读取的房间。${message(error)}`;
        roomFeedback.className = 'inline-error';
      }
      return;
    } finally {
      if (current()) {
        roomRequest = null;
        roomRefresh.disabled = false;
      }
    }
    loadRoomPanels();
    readiness.load();
  }

  const faqArea = el('div');
  let faqRows = [];
  let faqNext = null;
  let faqSequence = 0;

  function drawFaq() {
    if (!faqRows.length) { faqArea.replaceChildren(empty('暂无常用回复。')); return; }
    faqArea.replaceChildren(table(['问题', '版本', '操作'], faqRows.map((faq) => {
      const published = faq.published_revision != null;
      const changed = published && faq.draft_revision !== faq.published_revision;
      return [faq.question || faq.published_question, pill(published ? 'active' : 'expired', changed ? '有更新草稿' : (published ? '已发布' : '草稿')),
        button('编辑', () => faqEditor(faq.id), 'btn-small')];
    })));
    if (faqNext) faqArea.append(el('div', { class: 'pager' }, button('加载更多', () => loadFaq(faqNext), 'btn-small')));
  }

  async function loadFaq(cursor) {
    const current = ++faqSequence;
    faqArea.replaceChildren(empty('正在读取常用回复…'));
    try {
      const { data } = await api(`/faq${query({ room_id: chooseRoom.value, cursor, limit: 30 })}`);
      if (current !== faqSequence) return;
      faqRows = cursor ? [...faqRows, ...data.items] : data.items;
      faqNext = data.next_cursor;
      drawFaq();
    } catch (error) {
      if (current === faqSequence && error.name !== 'AbortError') faqArea.replaceChildren(notice(message(error), 'inline-error'), button('重试', () => loadFaq(cursor)));
    }
  }

  async function faqEditor(id) {
    const view = el('div', { class: 'stack' }, empty('正在读取草稿…'));
    showDialog(id ? '编辑常用回复' : '新建常用回复', view);
    let item, draftTag, draftFingerprint, draftKey;
    try {
      if (id) ({ data: item, etag: draftTag } = await api(`/faq/${encodeURIComponent(id)}`));
      if (!view.closest('dialog')?.open) return;
    } catch (error) {
      if (view.isConnected) view.replaceChildren(notice(message(error), 'inline-error'), button('重试', () => faqEditor(id)));
      return;
    }
    const selectedRoom = item?.room_id || chooseRoom.value || settings.default_room_id || '';
    const faqRooms = roomOptions();
    if (item?.room_id && !faqRooms.some(([value]) => value === item.room_id)) {
      faqRooms.push([item.room_id, rooms.find((room) => room.id === item.room_id)?.label || '原直播间']);
    }
    const room = el('select', { required: true, disabled: Boolean(id) }, options([['', '请选择房间', true], ...faqRooms], selectedRoom));
    const question = el('input', { value: item?.question || '', required: true, maxlength: '200' });
    const answer = el('textarea', { required: true, maxlength: '1000', rows: '4' }, item?.answer || '');
    const save = saveButton('保存草稿');
    const error = errorArea();
    const feedback = notice('');
    feedback.hidden = true;
    const published = el('div');
    const publish = button('发布已保存的回复', () => act(publish, () => changePublication('publish')));
    const withdraw = button('撤回发布', () => {
      confirming = true;
      confirmationTitle.textContent = `撤回已发布版本 ${item.published_revision}？`;
      error.hidden = feedback.hidden = true;
      updateActions();
      cancelWithdraw.focus();
    }, 'btn-danger');
    const confirmWithdraw = button('确认撤回', () => act(confirmWithdraw, () => changePublication('withdraw')), 'btn-danger');
    const cancelWithdraw = button('取消撤回', () => {
      confirming = false;
      updateActions();
      withdraw.focus();
    });
    const confirmationTitle = el('strong');
    const confirmation = el('div', { class: 'notice stack', hidden: true },
      confirmationTitle, el('p', {}, '撤回后，这条回复不再自动播报。已保存的草稿和当前输入都会保留。'),
      el('div', { class: 'actions' }, cancelWithdraw, confirmWithdraw));
    const form = el('form', { class: 'form' }, field('适用直播间', room), field('问题', question), field('答复', answer),
      published, error, feedback, el('div', { class: 'actions' }, save, publish, withdraw), confirmation);
    view.replaceChildren(form);
    const publicationKeys = new Map();
    let processing = false;
    let confirming = false;

    function updateActions() {
      if (item?.room_id) room.value = item.room_id;
      room.disabled = processing || Boolean(item?.id);
      publish.hidden = !item?.id;
      withdraw.hidden = item?.published_revision == null;
      confirmation.hidden = !confirming;
      save.disabled = publish.disabled = withdraw.disabled = processing || confirming;
      confirmWithdraw.disabled = cancelWithdraw.disabled = processing;
    }

    function drawPublished() {
      updateActions();
      const draftIsPublished = item?.draft_revision === item?.published_revision;
      const questionText = item?.published_question ?? (draftIsPublished ? item?.question : null);
      const answerText = item?.published_answer ?? (draftIsPublished ? item?.answer : null);
      published.replaceChildren(item?.published_revision != null ? el('div', { class: 'notice' },
        el('strong', {}, `已发布版本 ${item.published_revision}`), questionText && el('p', {}, questionText), answerText && el('p', {}, answerText))
        : el('p', { class: 'muted small' }, '当前未发布。保存草稿后可发布。'));
    }

    async function readLatest({ mergeDraft = false } = {}) {
      const previous = item;
      ({ data: item, etag: draftTag } = await api(`/faq/${encodeURIComponent(item.id)}`));
      if (mergeDraft) {
        if (question.value.trim() === previous.question.trim()) question.value = item.question;
        if (answer.value.trim() === previous.answer.trim()) answer.value = item.answer;
      }
      drawPublished();
    }

    async function conflict(error) {
      if (error.status !== 412 || !item) throw error;
      await readLatest({ mergeDraft: true });
      readiness.load(item.room_id);
      const publication = item.published_revision == null ? '当前未发布' : `已发布版本 ${item.published_revision}`;
      throw new Error(`另一端更新了这条回复。当前草稿第 ${item.draft_revision} 版，${publication}。本次修改已保留，其余字段已同步。服务器问题为「${item.question}」，答复为「${item.answer}」。请核对后再操作。`);
    }

    async function act(control, execute) {
      await run(control, error, async () => {
        processing = true;
        feedback.hidden = true;
        updateActions();
        try { await execute(); }
        catch (failure) { await conflict(failure); }
        finally { processing = confirming = false; }
      });
      updateActions();
    }

    async function applyChange(response, label) {
      item = response.data;
      if (response.etag) draftTag = response.etag;
      else await readLatest();
      drawPublished();
      feedback.textContent = label;
      feedback.hidden = false;
      await loadFaq();
    }

    async function changePublication(action) {
      if (action === 'publish' && (question.value.trim() !== item.question || answer.value.trim() !== item.answer)) {
        throw new Error('请先保存当前编辑内容，再发布回复。');
      }
      if (!draftTag) throw new Error('缺少草稿版本，请重新打开该条回复。');
      const fingerprint = `${action}:${draftTag}`;
      if (!publicationKeys.has(fingerprint)) publicationKeys.set(fingerprint, idempotencyKey());
      const response = await api(`/faq/${encodeURIComponent(item.id)}/${action}`, {
        method: 'POST', headers: { 'If-Match': draftTag, 'Idempotency-Key': publicationKeys.get(fingerprint) },
      });
      publicationKeys.delete(fingerprint);
      readiness.load(response.data.room_id);
      await applyChange(response, action === 'publish' ? '回复已发布，之后生成的回复会使用此版本。' : '已撤回发布。草稿和当前输入已保留。');
    }

    form.addEventListener('submit', (event) => {
      event.preventDefault();
      act(save, async () => {
        const body = { question: question.value.trim(), answer: answer.value.trim() };
        if (!body.question || !body.answer) throw new Error('请填写问题和答复。');
        if (item?.id && !draftTag) throw new Error('缺少草稿版本，请重新打开该条回复。');
        const createBody = { room_id: room.value, ...body };
        const next = JSON.stringify(createBody);
        if (next !== draftFingerprint) { draftFingerprint = next; draftKey = idempotencyKey(); }
        const response = item?.id
          ? await api(`/faq/${encodeURIComponent(item.id)}`, { method: 'PATCH', body, headers: { 'If-Match': draftTag } })
          : await api('/faq', { method: 'POST', body: createBody, headers: { 'Idempotency-Key': draftKey } });
        await applyChange(response, `草稿第 ${response.data.draft_revision} 版已保存。`);
      });
    });
    drawPublished();
  }

  chooseRoom.addEventListener('change', () => {
    linkedRoomId = '';
    linkNotice.hidden = true;
    loadFaq();
    readiness.load();
  });
  signal.addEventListener('abort', () => {
    roomRequest?.abort();
    firstRoomRequest?.abort();
  }, { once: true });
  updateVersion();
  refreshRoomControls();
  refreshVoiceControl();
  updateAgentVisibility();
  const roomPanel = panel('授权直播间', '默认房间用于下一场。', el('div', { class: 'stack' },
    el('div', { class: 'surface-body stack' }, roomForm,
      roomFeedback, firstRoomStatus), roomList),
    el('div', { class: 'actions' }, roomRefresh, button('添加直播间', openRoomPicker, 'btn-small')));
  const voicePanel = panel('声音', '保存的音色用于随后生成的回复。', el('div', { class: 'surface-body stack' },
    voicePending, noVoices, voiceForm, voiceError, voiceFeedback, audition.element), voiceRefresh);
  const modelPanel = panel('模型与智能体', '先使用已审核回复。启用百炼智能体后，仅在规则未命中时请求智能体，并按回退策略处理失败。',
    el('div', { class: 'surface-body stack' }, modelForm, agentProviderForm, agentAppIdForm, agentFallbackForm));
  const faqPanel = panel('常用回复', '按直播间保存草稿和发布固定问答。', el('div', { class: 'stack' },
    el('div', { class: 'surface-body' }, field('筛选直播间', chooseRoom)), faqArea),
    el('div', { class: 'actions' }, replyPreview, replyEvaluation, button('新增回复', () => faqEditor(), 'btn-small')));
  const devicePanel = panel('Android 现场操作', '', el('div', { class: 'surface-body' }, facts([
    ['开场', '在 Android 确认房间并启动助播'], ['USB 音频', '连接设备后在 Android 自检'], ['直播中', '在 Android 暂停、接管或结束助播'],
  ])));
  const deviceStatus = deviceStatusPanel(api, { signal, manage: true });
  const usage = providerUsagePanel(api, { workspaceId: user.workspace_id });
  container.replaceChildren(heading('直播配置', `${user.workspace_name || '商户工作区'} · Web 和 Android 共享已保存的配置`), version,
    el('div', { class: 'settings-grid' }, el('div', { class: 'stack' }, roomPanel, voicePanel, modelPanel, usage.element, narration.element),
      el('div', { class: 'stack' }, faqPanel, readiness.element, knowledge.element, deviceStatus.element, devicePanel)));
  if (audioRoomId) {
    readiness.element.focus({ preventScroll: true });
    readiness.element.scrollIntoView({ block: 'start' });
  }
  await Promise.all([reloadVoices(false), loadFaq(), readiness.load(), knowledge.load(), narration.load(), deviceStatus.load(), loadFirstRoom(), usage.load(),
    faqId && !audioRoomId ? faqEditor(faqId) : null]);
}
