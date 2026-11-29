package cn.zbzs.liveassistant

import android.media.AudioManager
import java.io.IOException

internal enum class UsbAudioFocusInterruption(val code: String, val message: String) {
    LOST("audio_focus_lost", "系统音频已中断，送音已停止。"),
    UNAVAILABLE("audio_focus_unavailable", "系统音频暂不可用。请结束通话或关闭占用音频的应用后重试。"),
}

internal class UsbAudioFocusException(val interruption: UsbAudioFocusInterruption) : IOException(interruption.message)

internal enum class UsbOutputRouteFailure(val message: String) {
    PREFERENCE_REJECTED("系统未能选定 USB 音频输出"),
    NOT_ROUTED("音频未路由至已验证的 USB 输出"),
    CHANGED("USB 输出路由已切换，送音已停止"),
}

internal class UsbOutputRouteException(val failure: UsbOutputRouteFailure) : IOException(failure.message)

internal fun isUsbAudioFocusLoss(change: Int): Boolean = change == AudioManager.AUDIOFOCUS_LOSS ||
    change == AudioManager.AUDIOFOCUS_LOSS_TRANSIENT || change == AudioManager.AUDIOFOCUS_LOSS_TRANSIENT_CAN_DUCK

internal fun isTelephoneAudioMode(mode: Int): Boolean = mode == AudioManager.MODE_RINGTONE || mode == AudioManager.MODE_IN_CALL

internal class UsbAudioFocusLifetime {
    private var interruption: UsbAudioFocusInterruption? = null
    private var routeFailure: UsbOutputRouteFailure? = null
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

    @Synchronized fun stopForRouteFailure(failure: UsbOutputRouteFailure): Boolean {
        if (closed || interruption != null) return false
        routeFailure = failure
        closed = true
        return true
    }

    @Synchronized fun takeRelease(): Boolean {
        if (!requestReturned || released || !closed && interruption == null) return false
        released = true
        return true
    }

    @Synchronized fun throwInterruption() {
        interruption?.let { throw UsbAudioFocusException(it) }
        routeFailure?.let { throw UsbOutputRouteException(it) }
    }

    @Synchronized fun requireOpen() {
        throwInterruption()
        if (closed) throw IOException("送音已停止")
    }
}
