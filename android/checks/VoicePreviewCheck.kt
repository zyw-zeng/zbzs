package cn.zbzs.liveassistant

import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.security.MessageDigest
import java.util.Base64

fun main() {
    val wav = ByteBuffer.allocate(44 + 50).order(ByteOrder.LITTLE_ENDIAN).apply {
        put("RIFF".toByteArray()).putInt(36 + 50).put("WAVEfmt ".toByteArray()).putInt(16)
        putShort(1).putShort(1).putInt(24_000).putInt(48_000).putShort(2).putShort(16)
        put("data".toByteArray()).putInt(50)
    }.array()
    val encoded = Base64.getEncoder().encodeToString(wav)
    val digest = MessageDigest.getInstance("SHA-256").digest(wav).joinToString("") { "%02x".format(it) }
    fun decode(voice: String = "selected", format: String = "audio/wav", source: String = "fixture",
               duration: Int = 2, hash: String = digest, payload: String = encoded) =
        decodeVoicePreview("selected", voice, format, source, duration, hash, payload)
    val preview = decode()
    check(preview.fixture && preview.pcm.sampleRate == 24_000 && preview.pcm.bytes.size == 50)
    check(!decode(source = "provider").fixture)
    check(runCatching { decode(voice = "other") }.isFailure)
    check(runCatching { decode(format = "audio/mpeg") }.isFailure)
    check(runCatching { decode(source = "unknown") }.isFailure)
    check(runCatching { decode(duration = 1) }.isFailure)
    check(runCatching { decode(hash = "0".repeat(64)) }.isFailure)
    check(runCatching { decode(payload = "A".repeat(384_064)) }.isFailure)
    check(runCatching { decode(payload = encoded.trimEnd('=')) }.isFailure)
    check(listOf("", "ready", "ended", "failed", "interrupted").all(::voicePreviewSceneAllowsPlayback))
    check(listOf("starting", "active", "paused", "stopping", "unknown").none(::voicePreviewSceneAllowsPlayback))
    check(!voicePreviewUsbReady(outputPresent = true, verified = false))
    check(voicePreviewUsbReady(outputPresent = true, verified = true))
    check(!voicePreviewUsbReady(outputPresent = false, verified = true))
    val voices = mapOf("original" to "原音色", "alternate" to "备用音色")
    check(voicePickerDisplay("original", voices, "", "").selectedId == "original")
    val unset = voicePickerDisplay("", voices, "", "")
    check(unset.savedLabel == "默认音色  尚未设置" && unset.selectedId.isEmpty())
    val unavailable = voicePickerDisplay("original", voices - "original", "original", "original")
    check(unavailable.savedLabel == "已保存的默认音色不可用" && unavailable.selectedId.isEmpty())
    check(voicePickerDisplay("", voices, "original", "original") == unset)
    check(voicePickerDisplay("", voices, "alternate", "original").selectedId == "alternate")
    check(voicePickerDisplay("original", emptyMap(), "original", "original") == unavailable)
    println("Voice preview checks passed.")
}
