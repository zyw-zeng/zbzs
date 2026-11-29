package cn.zbzs.liveassistant

import android.content.Context
import android.media.AudioAttributes
import android.media.AudioDeviceCallback
import android.media.AudioDeviceInfo
import android.media.AudioFocusRequest
import android.media.AudioFormat
import android.media.AudioManager
import android.media.AudioRecord
import android.media.AudioRouting
import android.media.AudioTrack
import android.media.MediaRecorder
import android.os.Build
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import java.io.IOException
import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.util.concurrent.ExecutionException
import java.util.concurrent.FutureTask
import java.util.concurrent.TimeUnit
import kotlin.math.PI
import kotlin.math.roundToInt
import kotlin.math.sin

internal data class UsbRoute(val output: AudioDeviceInfo?, val input: AudioDeviceInfo?) {
    val label get() = output?.productName?.toString().orEmpty()
    val loopbackPorts get() = output?.let { out -> input?.let { out.id to it.id } }
}

internal object VerifiedRoute {
    private val readiness = UsbLoopbackVerification()
    private var observingRemovals = false

    fun begin(route: UsbRoute) = readiness.begin(route.loopbackPorts)
    fun isPending(attempt: UsbLoopbackVerification.Attempt) = readiness.isPending(attempt)
    fun cancel(attempt: UsbLoopbackVerification.Attempt) = readiness.cancel(attempt)
    fun cancelPending() = readiness.cancelPending()
    fun complete(attempt: UsbLoopbackVerification.Attempt, route: UsbRoute) = readiness.complete(attempt, route.loopbackPorts)
    fun matches(route: UsbRoute) = readiness.matches(route.loopbackPorts)
    fun verification(route: UsbRoute) = readiness.verification(route.loopbackPorts)
    fun isCurrent(proof: UsbLoopbackVerification.Attempt) = readiness.isCurrent(proof)
    fun invalidate(proof: UsbLoopbackVerification.Attempt) = readiness.invalidate(proof)

    @Synchronized fun observeRemovals(manager: AudioManager) {
        if (observingRemovals) return
        // Keep detecting USB removal while the Activity and playback service are both closed.
        val callback = object : AudioDeviceCallback() {
            override fun onAudioDevicesRemoved(removedDevices: Array<out AudioDeviceInfo>) {
                readiness.removePorts(removedDevices.map { it.id })
            }
        }
        manager.registerAudioDeviceCallback(callback, Handler(Looper.getMainLooper()))
        observingRemovals = true
    }
}

internal class UsbAudio(context: Context) {
    private val manager = context.applicationContext.getSystemService(AudioManager::class.java)
    private val routeLock = Any()
    private var activeClip: ActiveClip? = null

    private class ActiveClip(val track: AudioTrack, val request: AudioFocusRequest,
                             val onFocusInterrupted: (UsbAudioFocusInterruption) -> Unit) {
        val focus = UsbAudioFocusLifetime()
    }

    init {
        VerifiedRoute.observeRemovals(manager)
    }

    fun route(): UsbRoute {
        val outputs = manager.getDevices(AudioManager.GET_DEVICES_OUTPUTS).filter(::isUsb)
        val inputs = manager.getDevices(AudioManager.GET_DEVICES_INPUTS).filter(::isUsb)
        if (Build.VERSION.SDK_INT >= 28) {
            for (output in outputs) {
                val input = inputs.firstOrNull { output.address.isNotEmpty() && output.address == it.address }
                if (input != null) return UsbRoute(output, input)
            }
        }
        return UsbRoute(outputs.firstOrNull(), if (outputs.size <= 1) inputs.singleOrNull() else null)
    }

    fun observe(update: () -> Unit): AudioDeviceCallback {
        val callback = object : AudioDeviceCallback() {
            override fun onAudioDevicesAdded(addedDevices: Array<out AudioDeviceInfo>) {
                if (addedDevices.any(::isUsb)) update()
            }

            override fun onAudioDevicesRemoved(removedDevices: Array<out AudioDeviceInfo>) {
                if (removedDevices.any(::isUsb)) update()
            }
        }
        manager.registerAudioDeviceCallback(callback, Handler(Looper.getMainLooper()))
        return callback
    }

    fun forget(callback: AudioDeviceCallback) {
        manager.unregisterAudioDeviceCallback(callback)
    }

    fun stop() = stopClip()

    private fun stopClip(expected: ActiveClip? = null, routeFailure: UsbOutputRouteFailure? = null) {
        val clip = synchronized(routeLock) {
            val current = activeClip ?: return
            if (expected != null && current !== expected) return
            if (routeFailure == null) current.focus.close()
            else if (!current.focus.stopForRouteFailure(routeFailure)) return
            activeClip = null
            pauseAndFlush(current.track)
            current
        }
        releaseFocus(clip)
    }

    private fun pauseAndFlush(track: AudioTrack) {
        runCatching { track.pause() }
        runCatching { track.flush() }
    }

    private fun releaseFocus(clip: ActiveClip) {
        if (clip.focus.takeRelease()) runCatching { manager.abandonAudioFocusRequest(clip.request) }
    }

    private fun interruptFocus(clip: ActiveClip, reason: UsbAudioFocusInterruption) {
        synchronized(routeLock) {
            if (activeClip !== clip || !clip.focus.interrupt(reason)) return
            pauseAndFlush(clip.track)
        }
        try {
            clip.onFocusInterrupted(reason)
        } finally {
            releaseFocus(clip)
        }
    }

    @Synchronized
    fun play(pcm: Pcm, stillValid: () -> Boolean, beforeSound: () -> Unit = {},
             onFocusInterrupted: (UsbAudioFocusInterruption) -> Unit = {}, onPlaying: () -> Unit = {}) {
        val output = route().output ?: throw IOException("未发现 USB 音频输出")
        playOn(output, pcm, stillValid, beforeSound, onFocusInterrupted, onPlaying)
    }

    @Synchronized
    fun playOn(output: AudioDeviceInfo, pcm: Pcm, stillValid: () -> Boolean,
               beforeSound: () -> Unit = {}, onFocusInterrupted: (UsbAudioFocusInterruption) -> Unit = {},
               onPlaying: () -> Unit = {}) {
        val mask = if (pcm.channels == 1) AudioFormat.CHANNEL_OUT_MONO else AudioFormat.CHANNEL_OUT_STEREO
        val minimum = AudioTrack.getMinBufferSize(pcm.sampleRate, mask, AudioFormat.ENCODING_PCM_16BIT)
        if (minimum <= 0) throw IOException("系统不支持此语音格式")
        val attributes = AudioAttributes.Builder().setUsage(AudioAttributes.USAGE_MEDIA)
            .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH).build()
        val main = Handler(Looper.getMainLooper())
        lateinit var clip: ActiveClip
        val focusRequest = AudioFocusRequest.Builder(AudioManager.AUDIOFOCUS_GAIN_TRANSIENT_MAY_DUCK)
            .setAudioAttributes(attributes)
            .setWillPauseWhenDucked(true)
            .setAcceptsDelayedFocusGain(false)
            .setOnAudioFocusChangeListener({ change ->
                if (isUsbAudioFocusLoss(change)) interruptFocus(clip, UsbAudioFocusInterruption.LOST)
            }, main).build()
        val track = AudioTrack.Builder()
            .setAudioAttributes(attributes)
            .setAudioFormat(AudioFormat.Builder()
                .setSampleRate(pcm.sampleRate).setChannelMask(mask)
                .setEncoding(AudioFormat.ENCODING_PCM_16BIT).build())
            .setBufferSizeInBytes(minimum)
            .setTransferMode(AudioTrack.MODE_STREAM)
            .build()
        clip = ActiveClip(track, focusRequest, onFocusInterrupted)
        var routingChanged: AudioRouting.OnRoutingChangedListener? = null
        var timeout = 0L
        fun verifyValid() {
            clip.focus.requireOpen()
            if (!stillValid()) throw IOException("送音已停止")
        }
        fun verifyCall(reason: UsbAudioFocusInterruption) {
            if (isTelephoneAudioMode(manager.mode)) interruptFocus(clip, reason)
            verifyValid()
        }
        try {
            synchronized(routeLock) {
                verifyValid()
                if (track.state != AudioTrack.STATE_INITIALIZED) throw IOException("无法初始化 USB 音轨")
                if (!track.setPreferredDevice(output)) throw UsbOutputRouteException(UsbOutputRouteFailure.PREFERENCE_REJECTED)
                activeClip = clip
            }
            verifyCall(UsbAudioFocusInterruption.UNAVAILABLE)
            val granted = try {
                manager.requestAudioFocus(focusRequest) == AudioManager.AUDIOFOCUS_REQUEST_GRANTED
            } catch (_: SecurityException) {
                false
            } finally {
                clip.focus.requestFinished()
                releaseFocus(clip)
            }
            if (!granted) interruptFocus(clip, UsbAudioFocusInterruption.UNAVAILABLE)
            verifyCall(UsbAudioFocusInterruption.LOST)
            synchronized(routeLock) {
                verifyValid()
                track.play()
            }
            val frameBytes = pcm.channels * 2
            val silence = ByteArray(pcm.sampleRate / 50 * frameBytes)
            val routeDeadline = SystemClock.elapsedRealtime() + 750
            var silenceWritten = 0
            while (track.routedDevice?.id != output.id) {
                verifyValid()
                if (SystemClock.elapsedRealtime() >= routeDeadline) throw UsbOutputRouteException(UsbOutputRouteFailure.NOT_ROUTED)
                val count = track.write(silence, 0, silence.size, AudioTrack.WRITE_NON_BLOCKING)
                if (count < 0) throw IOException("无法验证 USB 输出路由")
                silenceWritten += count
                Thread.sleep(10)
            }
            routingChanged = AudioRouting.OnRoutingChangedListener {
                if (track.routedDevice?.id != output.id) stopClip(clip, UsbOutputRouteFailure.CHANGED)
            }
            track.addOnRoutingChangedListener(routingChanged, main)
            var nextCallCheck = 0L
            fun verifyRoute() {
                verifyValid()
                if (track.routedDevice?.id != output.id) throw UsbOutputRouteException(UsbOutputRouteFailure.CHANGED)
                if (track.playState != AudioTrack.PLAYSTATE_PLAYING) throw IOException("USB 音轨已停止")
                val now = SystemClock.elapsedRealtime()
                if (now >= nextCallCheck) {
                    verifyCall(UsbAudioFocusInterruption.LOST)
                    nextCallCheck = now + 100
                }
                if (now > timeout) throw IOException("USB 送音超时")
            }
            val chunkSize = pcm.sampleRate / 100 * frameBytes
            val progress = UsbPlaybackProgress(silenceWritten / frameBytes, pcm.bytes.size / frameBytes)
            timeout = SystemClock.elapsedRealtime() + 2000 + pcm.bytes.size.toLong() * 1000 / frameBytes / pcm.sampleRate
            verifyRoute()
            beforeSound()
            var offset = 0
            fun playedFrames(): Int {
                verifyRoute()
                val frames = track.playbackHeadPosition
                if (progress.firstPcmPlayed(frames, pcmQueued = offset >= frameBytes)) onPlaying()
                return frames
            }
            while (offset < pcm.bytes.size) {
                playedFrames()
                val count = track.write(pcm.bytes, offset,
                    minOf(chunkSize, pcm.bytes.size - offset), AudioTrack.WRITE_NON_BLOCKING)
                if (count < 0) throw IOException("USB 写入失败（$count）")
                if (count == 0) Thread.sleep(5) else offset += count
            }
            while (playedFrames() < progress.endFrame) Thread.sleep(5)
            verifyRoute()
        } catch (error: Exception) {
            clip.focus.throwInterruption()
            throw error
        } finally {
            try {
                synchronized(routeLock) {
                    clip.focus.close()
                    if (activeClip === clip) {
                        activeClip = null
                        pauseAndFlush(track)
                    }
                    routingChanged?.let { track.removeOnRoutingChangedListener(it) }
                    track.release()
                }
            } finally {
                releaseFocus(clip)
            }
        }
    }

    fun verifyLoopback(selected: UsbRoute, stillValid: () -> Boolean) {
        if (!stillValid()) throw IOException("回送测试已取消")
        if (isTelephoneAudioMode(manager.mode)) throw UsbAudioFocusException(UsbAudioFocusInterruption.UNAVAILABLE)
        val input = selected.input ?: throw IOException("未检测到 USB 麦克风")
        val output = selected.output ?: throw IOException("未检测到 USB 音频输出")
        if (route().loopbackPorts != selected.loopbackPorts) throw IOException("测试期间 USB 路由已更换")
        val rate = 48000
        val bytes = AudioRecord.getMinBufferSize(rate, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT)
        if (bytes <= 0) throw IOException("USB 麦克风录音格式不可用")
        val record = AudioRecord.Builder()
            .setAudioSource(MediaRecorder.AudioSource.MIC)
            .setAudioFormat(AudioFormat.Builder().setSampleRate(rate)
                .setChannelMask(AudioFormat.CHANNEL_IN_MONO).setEncoding(AudioFormat.ENCODING_PCM_16BIT).build())
            .setBufferSizeInBytes(maxOf(bytes, rate / 5))
            .build()
        val samples = ShortArray(rate * 3)
        val inputRoute = UsbLoopbackInputRoute(input.id)
        val routingChanged = AudioRouting.OnRoutingChangedListener { inputRoute.matches(it.routedDevice?.id) }
        var observingInput = false
        fun requireCaptureInput() {
            if (!inputRoute.matches(record.routedDevice?.id)) throw IOException("USB 麦克风路由已变化，请重新验证")
        }
        fun readCapture(position: Int): Int {
            requireCaptureInput()
            val count = record.read(samples, position, samples.size - position, AudioRecord.READ_NON_BLOCKING)
            requireCaptureInput()
            if (count < 0) throw IOException("USB 麦克风录音失败")
            return count
        }
        val capture = FutureTask {
            var position = 0
            val until = SystemClock.elapsedRealtime() + 3500
            while (stillValid() && position < samples.size && SystemClock.elapsedRealtime() < until) {
                val count = readCapture(position)
                if (count == 0) Thread.sleep(10) else position += count
            }
            requireCaptureInput()
            position
        }
        try {
            if (record.state != AudioRecord.STATE_INITIALIZED || !record.setPreferredDevice(input)) {
                throw IOException("无法选定 USB 麦克风")
            }
            if (!stillValid()) throw IOException("回送测试已取消")
            record.startRecording()
            if (record.recordingState != AudioRecord.RECORDSTATE_RECORDING) throw IOException("无法开始 USB 录音")
            val inputDeadline = SystemClock.elapsedRealtime() + 750
            while (record.routedDevice?.id != input.id) {
                if (!stillValid()) throw IOException("回送测试已取消")
                if (SystemClock.elapsedRealtime() >= inputDeadline) throw IOException("Android 未将录音路由到 USB 麦克风")
                Thread.sleep(10)
            }
            if (!stillValid()) throw IOException("回送测试已取消")
            record.addOnRoutingChangedListener(routingChanged, Handler(Looper.getMainLooper()))
            observingInput = true
            // AudioRecord may still have samples buffered from before the input route was confirmed.
            while (readCapture(0) > 0) {
                if (!stillValid()) throw IOException("回送测试已取消")
                if (SystemClock.elapsedRealtime() >= inputDeadline) throw IOException("无法清空 USB 录音缓冲，请重新验证")
            }
            if (!stillValid()) throw IOException("回送测试已取消")
            Thread(capture, "usb-loopback-record").start()
            playOn(output, Pcm.testTone(), {
                if (stillValid() && !capture.isCancelled) {
                    requireCaptureInput()
                    true
                } else false
            })
            if (!stillValid()) throw IOException("回送测试已取消")
            val count = try {
                capture.get(4, TimeUnit.SECONDS)
            } catch (error: ExecutionException) {
                throw IOException(error.cause?.message ?: "USB 麦克风录音失败", error.cause)
            }
            if (!Pcm.containsTestTone(samples, count)) throw IOException("USB 麦克风未收到测试信号")
            if (!stillValid()) throw IOException("回送测试已取消")
            requireCaptureInput()
            if (route().loopbackPorts != selected.loopbackPorts) throw IOException("测试期间 USB 路由已更换")
        } finally {
            if (observingInput) record.removeOnRoutingChangedListener(routingChanged)
            capture.cancel(true)
            runCatching(record::stop)
            record.release()
        }
    }

    private fun isUsb(device: AudioDeviceInfo) = device.type in setOf(
        AudioDeviceInfo.TYPE_USB_DEVICE, AudioDeviceInfo.TYPE_USB_HEADSET, AudioDeviceInfo.TYPE_USB_ACCESSORY
    )
}

internal class UsbPlaybackProgress(private val silenceFrames: Int, pcmFrames: Int) {
    val endFrame = silenceFrames + pcmFrames
    private var reportedStart = false

    fun firstPcmPlayed(headFrames: Int, pcmQueued: Boolean): Boolean {
        if (reportedStart || !pcmQueued || headFrames <= silenceFrames) return false
        reportedStart = true
        return true
    }
}

internal data class Pcm(val bytes: ByteArray, val sampleRate: Int, val channels: Int) {
    fun forUsb(): Pcm {
        if (sampleRate == 48000 && channels == 2) return this
        val inputFrameSize = channels * 2
        val inputFrames = bytes.size / inputFrameSize
        val outputFrames = maxOf(1, (inputFrames.toLong() * 48000 / sampleRate).toInt())
        val source = ByteBuffer.wrap(bytes).order(ByteOrder.LITTLE_ENDIAN)
        val output = ByteBuffer.allocate(outputFrames * 4).order(ByteOrder.LITTLE_ENDIAN)
        repeat(outputFrames) { index ->
            val position = index.toLong() * sampleRate
            val current = (position / 48000).toInt()
            val following = minOf(current + 1, inputFrames - 1)
            val fraction = (position % 48000).toInt()
            repeat(2) { channel ->
                val sampleOffset = if (channels == 1) 0 else 2 * channel
                val currentSample = source.getShort(current * inputFrameSize + sampleOffset).toInt()
                val followingSample = source.getShort(following * inputFrameSize + sampleOffset).toInt()
                output.putShort(((currentSample * (48000 - fraction) + followingSample * fraction) / 48000).toShort())
            }
        }
        return Pcm(output.array(), 48000, 2)
    }

    companion object {
        fun fromWav(wav: ByteArray): Pcm {
            if (wav.size < 44) throw IOException("WAV 数据过短")
            val data = ByteBuffer.wrap(wav).order(ByteOrder.LITTLE_ENDIAN)
            fun code(offset: Int) = String(wav, offset, 4, Charsets.US_ASCII)
            if (code(0) != "RIFF" || code(8) != "WAVE") throw IOException("音频必须使用 PCM WAV")

            var sampleRate = 0
            var channels = 0
            var start = 0
            var size = 0
            var offset = 12
            while (offset <= wav.size - 8) {
                val length = data.getInt(offset + 4)
                val body = offset + 8
                if (length < 0 || length > wav.size - body) throw IOException("WAV 数据段长度有误")
                when (code(offset)) {
                    "fmt " -> {
                        if (length < 16 || data.getShort(body).toInt() != 1 ||
                            data.getShort(body + 14).toInt() != 16
                        ) throw IOException("只支持 16 位线性 PCM WAV")
                        channels = data.getShort(body + 2).toInt()
                        sampleRate = data.getInt(body + 4)
                    }
                    "data" -> if (start == 0) {
                        start = body
                        size = length
                    }
                }
                if (sampleRate != 0 && start != 0) break
                offset = body + length + (length and 1)
            }
            if (sampleRate !in 8000..96000 || channels !in 1..2 ||
                size <= 0 || size % (channels * 2) != 0
            ) throw IOException("WAV 采样率、声道或数据长度有误")
            return Pcm(wav.copyOfRange(start, start + size), sampleRate, channels)
        }

        fun testTone(): Pcm {
            val sampleRate = 48000
            val samples = sampleRate * 2
            val bytes = ByteBuffer.allocate(samples * 4).order(ByteOrder.LITTLE_ENDIAN)
            repeat(samples) { sample ->
                val withinBurst = sample % (sampleRate / 2)
                val level = when {
                    withinBurst < 240 -> withinBurst / 240.0
                    withinBurst < 14160 -> 1.0
                    withinBurst < 14400 -> (14400 - withinBurst) / 240.0
                    else -> 0.0
                }
                val value = (level * 4800 * sin(2 * PI * 660 * sample / sampleRate)).roundToInt().toShort()
                bytes.putShort(value)
                bytes.putShort(value)
            }
            return Pcm(bytes.array(), sampleRate, 2)
        }

        fun containsTestTone(samples: ShortArray, count: Int): Boolean {
            val step = 2 * PI * 660 / 48000
            val size = 4800
            val sinWave = DoubleArray(size) { sin(step * it) }
            val cosWave = DoubleArray(size) { sin(step * it + PI / 2) }
            var matches = 0
            for (start in 0..count - size step size) {
                var sinSum = 0.0
                var cosSum = 0.0
                var energy = 0.0
                for (offset in 0 until size) {
                    val sample = samples[start + offset].toDouble()
                    sinSum += sample * sinWave[offset]
                    cosSum += sample * cosWave[offset]
                    energy += sample * sample
                }
                if (energy > 10000.0 * size && 2 * (sinSum * sinSum + cosSum * cosSum) > 0.5 * energy * size) {
                    matches++
                }
            }
            return matches >= 4
        }
    }
}
