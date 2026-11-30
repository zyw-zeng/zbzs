import { el, button, errorArea, message } from './ui.js';

const maxDuration = 6_000;
const samplesPerSecond = 24_000;
const bytesPerSecond = samplesPerSecond * 2;
const headerSize = 44;
const maxWavBytes = headerSize + bytesPerSecond * maxDuration / 1_000;
const maxBase64Length = Math.ceil(maxWavBytes / 3) * 4;
const invalidAudio = '试听音频校验失败，请重新准备。';

function validWav(bytes, duration) {
  const dataLength = bytes.length - headerSize;
  if (dataLength <= 0 || dataLength % 2 || bytes.length > maxWavBytes
    || duration !== Math.ceil(dataLength * 1_000 / bytesPerSecond)) return false;
  const wav = new DataView(bytes.buffer);
  const tag = (offset) => String.fromCharCode(...bytes.subarray(offset, offset + 4));
  return tag(0) === 'RIFF' && wav.getUint32(4, true) === bytes.length - 8 && tag(8) === 'WAVE'
    && tag(12) === 'fmt ' && wav.getUint32(16, true) === 16 && wav.getUint16(20, true) === 1 && wav.getUint16(22, true) === 1
    && wav.getUint32(24, true) === samplesPerSecond && wav.getUint32(28, true) === bytesPerSecond
    && wav.getUint16(32, true) === 2 && wav.getUint16(34, true) === 16 && tag(36) === 'data' && wav.getUint32(40, true) === dataLength;
}

async function decode(data, voiceId) {
  const { voice_profile_id, format, source, duration_ms, sha256, wav_base64 } = data || {};
  if (voice_profile_id !== voiceId || format !== 'audio/wav' || (source !== 'fixture' && source !== 'provider')
    || !Number.isInteger(duration_ms) || duration_ms < 1 || duration_ms > maxDuration
    || typeof sha256 !== 'string' || !/^[0-9a-f]{64}$/.test(sha256)
    || typeof wav_base64 !== 'string' || wav_base64.length > maxBase64Length || wav_base64.length % 4
    || !/^[A-Za-z0-9+/]+={0,2}$/.test(wav_base64)) throw new Error(invalidAudio);
  const bytes = Uint8Array.from(atob(wav_base64), (byte) => byte.charCodeAt(0));
  if (!validWav(bytes, duration_ms)) throw new Error(invalidAudio);
  if (globalThis.crypto?.subtle) {
    const digest = new Uint8Array(await crypto.subtle.digest('SHA-256', bytes));
    const actual = Array.from(digest, (byte) => byte.toString(16).padStart(2, '0')).join('');
    if (actual !== sha256) throw new Error(invalidAudio);
  }
  return bytes;
}

function previewError(error) {
  if (error.code === 'tts_quota_exhausted') return '今日 MiniMax 调用额度已用完，已缓存的音频仍可使用。';
  if (error.code === 'voice_provider_unavailable') return '当前音色供应商还没有接入试听服务，请联系管理员切换已配置的音色。';
  if (error.code === 'voice_preview_cooldown') {
    const seconds = error.details?.retry_after_seconds;
    return Number.isInteger(seconds) && seconds > 0
      ? `试听请求较频繁，请等待 ${seconds} 秒后重试。` : '试听请求较频繁，请稍后重试。';
  }
  if (error.code === 'voice_preview_unconfigured') return '当前未配置语音试听服务，请联系管理员。';
  if (error.code === 'voice_preview_failed') return '语音试听暂时不可用，请稍后重试。';
  if (error.code === 'voice_profile_not_found') return '当前音色已不可用，请重新选择音色。';
  return message(error);
}

export function voicePreview(api, select, signal) {
  const prepare = button('试听所选音色', load, 'btn-small');
  const status = el('p', { class: 'muted small', role: 'status', hidden: true });
  const error = errorArea();
  const audio = el('audio', { controls: true, preload: 'metadata', 'aria-label': '音色试听播放器', hidden: true });
  const element = el('div', { class: 'stack voice-preview' }, prepare, status, error, audio);
  let request = null;
  let objectUrl = '';

  function selectedVoice() {
    const option = select.selectedOptions[0];
    return option && !option.disabled ? option.value : '';
  }

  function describe(text) {
    status.textContent = text;
    status.hidden = !text;
  }

  function releaseAudio() {
    if (!objectUrl) return;
    audio.pause();
    audio.removeAttribute('src');
    audio.load();
    URL.revokeObjectURL(objectUrl);
    objectUrl = '';
    audio.hidden = true;
  }

  function updateButton() {
    prepare.disabled = signal.aborted || Boolean(request) || !selectedVoice();
    prepare.textContent = request ? '正在准备试听…' : '试听所选音色';
  }

  function reset() {
    request?.abort();
    request = null;
    releaseAudio();
    describe('');
    error.hidden = true;
    updateButton();
  }

  async function load() {
    const voiceId = selectedVoice();
    if (request || !voiceId || signal.aborted || !element.isConnected) return;
    releaseAudio();
    error.hidden = true;
    const controller = new AbortController();
    request = controller;
    const current = () => request === controller && !signal.aborted && element.isConnected && selectedVoice() === voiceId;
    describe('正在准备试听…');
    updateButton();
    try {
      const { data } = await api(`/voice-profiles/${encodeURIComponent(voiceId)}/preview`, {
        method: 'POST', body: {}, signal: controller.signal,
      });
      if (!current()) return;
      const wav = await decode(data, voiceId);
      if (!current()) return;
      objectUrl = URL.createObjectURL(new Blob([wav], { type: 'audio/wav' }));
      audio.src = objectUrl;
      audio.hidden = false;
      const label = data.source === 'fixture' ? '本地联调测试音' : '音色试听已准备';
      describe(`${label} · ${data.duration_ms / 1_000} 秒。请点击播放。`);
    } catch (failure) {
      if (current() && failure.name !== 'AbortError') {
        describe('');
        error.textContent = previewError(failure);
        error.hidden = false;
      }
    } finally {
      if (request === controller) {
        request = null;
        updateButton();
      }
    }
  }

  audio.addEventListener('error', () => {
    if (!objectUrl || !audio.error || signal.aborted) return;
    releaseAudio();
    describe('');
    error.textContent = '浏览器无法播放试听音频，请重新准备。';
    error.hidden = false;
  });
  select.addEventListener('change', reset, { signal });
  window.addEventListener('pagehide', reset, { signal });
  signal.addEventListener('abort', reset, { once: true });
  updateButton();
  return { element, reset };
}
