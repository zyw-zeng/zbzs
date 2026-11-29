package cn.zbzs.liveassistant

import android.media.AudioManager
import java.io.IOException

internal enum class UsbAudioFocusInterruption(val code: String, val message: String) {
    LOST("audio_focus_lost", "系统音频已中断，送音已停止。"),
    UNAVAILABLE("audio_focus_unavailable", "系统音频暂不可用。请结束通话或关闭占用音频的应用后重试。"),
}

internal class UsbAudioFocusException(val interruption: UsbAudioFocusInterruption) : IOException(interruption.message)

internal fun isUsbAudioFocusLoss(change: Int): Boolean = change == AudioManager.AUDIOFOCUS_LOSS ||
    change == AudioManager.AUDIOFOCUS_LOSS_TRANSIENT || change == AudioManager.AUDIOFOCUS_LOSS_TRANSIENT_CAN_DUCK

internal fun isTelephoneAudioMode(mode: Int): Boolean = mode == AudioManager.MODE_RINGTONE || mode == AudioManager.MODE_IN_CALL

internal class UsbAudioFocusLifetime {
    private var interruption: UsbAudioFocusInterruption? = null
    private var requestReturned = false
    private var closed = false
    private var released = false

    @Synchronized fun interrupt(reason: UsbAudioFocusInterruption): Boolean {
        if (closed || interruption != null) return false
        interruption = reason
        return true
    }

    @Synchronized fun requestFinished() {
        requestReturned = true
    }

    @Synchronized fun close() {
        closed = true
    }

    @Synchronized fun takeRelease(): Boolean {
        if (!requestReturned || released || !closed && interruption == null) return false
        released = true
        return true
    }

    @Synchronized fun throwInterruption() {
        interruption?.let { throw UsbAudioFocusException(it) }
    }

    @Synchronized fun requireOpen() {
        throwInterruption()
        if (closed) throw IOException("送音已停止")
    }
}
