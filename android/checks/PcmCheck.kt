package cn.zbzs.liveassistant

import java.nio.ByteBuffer
import java.nio.ByteOrder

fun main() {
    val wav = ByteBuffer.allocate(48).order(ByteOrder.LITTLE_ENDIAN).apply {
        put("RIFF".toByteArray())
        putInt(40)
        put("WAVEfmt ".toByteArray())
        putInt(16)
        putShort(1)
        putShort(1)
        putInt(24000)
        putInt(48000)
        putShort(2)
        putShort(16)
        put("data".toByteArray())
        putInt(4)
        putShort(1000)
        putShort(-1000)
    }.array()
    val usb = Pcm.fromWav(wav).forUsb()
    check(usb.sampleRate == 48000 && usb.channels == 2 && usb.bytes.size == 16)
    val converted = ByteBuffer.wrap(usb.bytes).order(ByteOrder.LITTLE_ENDIAN).asShortBuffer()
    check((0 until 8).map { converted.get(it).toInt() } == listOf(1000, 1000, 0, 0, -1000, -1000, -1000, -1000))
    check(runCatching { Pcm.fromWav(wav.copyOf(45)) }.isFailure)

    val tone = ByteBuffer.wrap(Pcm.testTone().bytes).order(ByteOrder.LITTLE_ENDIAN)
    val mono = ShortArray(96000) { tone.getShort(it * 4) }
    check(Pcm.containsTestTone(mono, mono.size))
    check(!Pcm.containsTestTone(ShortArray(mono.size), mono.size))
    println("PCM and loopback tone checks passed")
}
