package cn.zbzs.liveassistant

import java.io.IOException
import java.security.MessageDigest
import java.util.Base64

private const val PREVIEW_RATE = 24_000
private const val MAX_DURATION_MS = 6_000
private const val MAX_WAV_SIZE = 44 + PREVIEW_RATE * 2 * MAX_DURATION_MS / 1_000
private const val MAX_BASE64_SIZE = (MAX_WAV_SIZE + 2) / 3 * 4
private val sha256Hex = Regex("[0-9a-f]{64}")

internal data class VoicePreviewAudio(val pcm: Pcm, val fixture: Boolean)

internal data class VoicePickerDisplay(val savedLabel: String, val selectedId: String)

internal fun voicePickerDisplay(savedId: String, available: Map<String, String>, selectedId: String,
                                previousDefaultId: String): VoicePickerDisplay {
    val savedLabel = if (savedId.isEmpty()) "默认音色  尚未设置"
        else available[savedId]?.let { "默认音色  $it" } ?: "已保存的默认音色不可用"
    val retainedSelection = selectedId.takeIf {
        it in available && (it != previousDefaultId || savedId == previousDefaultId)
    }
    return VoicePickerDisplay(savedLabel, retainedSelection ?: savedId.takeIf(available::containsKey).orEmpty())
}

internal fun decodeVoicePreview(selectedVoice: String, voice: String, format: String, source: String,
                                durationMs: Int, sha256: String, base64: String): VoicePreviewAudio {
    if (selectedVoice.isEmpty() || voice != selectedVoice || format != "audio/wav" ||
        source !in setOf("provider", "fixture") || durationMs !in 1..MAX_DURATION_MS ||
        !sha256Hex.matches(sha256) || base64.length !in 1..MAX_BASE64_SIZE || base64.length % 4 != 0) {
        throw IOException("试听音频描述无效")
    }
    val wav = try {
        Base64.getDecoder().decode(base64)
    } catch (_: IllegalArgumentException) {
        throw IOException("试听音频编码无效")
    }
    if (wav.size !in 46..MAX_WAV_SIZE ||
        MessageDigest.getInstance("SHA-256").digest(wav).joinToString("") { "%02x".format(it) } != sha256) {
        throw IOException("试听音频完整性校验失败")
    }
    val pcm = Pcm.fromWav(wav)
    val frames = pcm.bytes.size / 2
    if (pcm.sampleRate != PREVIEW_RATE || pcm.channels != 1 || wav.size != 44 + pcm.bytes.size ||
        (frames * 1_000 + PREVIEW_RATE - 1) / PREVIEW_RATE != durationMs) {
        throw IOException("试听音频长度或格式有误")
    }
    return VoicePreviewAudio(pcm, source == "fixture")
}

internal fun voicePreviewSceneAllowsPlayback(status: String): Boolean =
    status in setOf("", "ready", "ended", "failed", "interrupted", "stopped")

internal fun voicePreviewUsbReady(outputPresent: Boolean, verified: Boolean): Boolean =
    outputPresent && verified
