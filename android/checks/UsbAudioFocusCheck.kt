package cn.zbzs.liveassistant

import android.media.AudioManager
import java.io.IOException

fun main() {
    check(isUsbAudioFocusLoss(AudioManager.AUDIOFOCUS_LOSS))
    check(isUsbAudioFocusLoss(AudioManager.AUDIOFOCUS_LOSS_TRANSIENT))
    check(isUsbAudioFocusLoss(AudioManager.AUDIOFOCUS_LOSS_TRANSIENT_CAN_DUCK))
    check(!isUsbAudioFocusLoss(AudioManager.AUDIOFOCUS_GAIN))
    check(isTelephoneAudioMode(AudioManager.MODE_RINGTONE))
    check(isTelephoneAudioMode(AudioManager.MODE_IN_CALL))
    check(!isTelephoneAudioMode(AudioManager.MODE_IN_COMMUNICATION))
    check(!isTelephoneAudioMode(AudioManager.MODE_NORMAL))

    val loss = UsbAudioFocusLifetime()
    check(loss.interrupt(UsbAudioFocusInterruption.LOST))
    check(!loss.interrupt(UsbAudioFocusInterruption.UNAVAILABLE))
    check(!loss.takeRelease())
    loss.requestFinished()
    check(loss.takeRelease())
    check(!loss.takeRelease())
    loss.close()
    val reported = runCatching { loss.requireOpen() }.exceptionOrNull() as UsbAudioFocusException
    check(reported.interruption.code == "audio_focus_lost")
    check(!loss.stopForRouteFailure(UsbOutputRouteFailure.CHANGED))

    val denied = UsbAudioFocusLifetime()
    denied.requestFinished()
    check(!denied.takeRelease())
    check(denied.interrupt(UsbAudioFocusInterruption.UNAVAILABLE))
    val rejected = runCatching { denied.requireOpen() }.exceptionOrNull() as UsbAudioFocusException
    check(rejected.interruption.code == "audio_focus_unavailable")
    check(denied.takeRelease())

    val cancelled = UsbAudioFocusLifetime()
    cancelled.close()
    check(!cancelled.takeRelease())
    cancelled.requestFinished()
    check(cancelled.takeRelease())
    check(!cancelled.interrupt(UsbAudioFocusInterruption.LOST))
    check(runCatching { cancelled.requireOpen() }.exceptionOrNull() is IOException)
    check(!cancelled.stopForRouteFailure(UsbOutputRouteFailure.CHANGED))

    val rerouted = UsbAudioFocusLifetime()
    rerouted.requestFinished()
    check(rerouted.stopForRouteFailure(UsbOutputRouteFailure.CHANGED))
    check(!rerouted.interrupt(UsbAudioFocusInterruption.LOST))
    check(!rerouted.stopForRouteFailure(UsbOutputRouteFailure.PREFERENCE_REJECTED))
    rerouted.close()
    val routeError = runCatching { rerouted.requireOpen() }.exceptionOrNull() as UsbOutputRouteException
    check(routeError.failure == UsbOutputRouteFailure.CHANGED)
    check(rerouted.takeRelease() && !rerouted.takeRelease())

    val next = UsbAudioFocusLifetime()
    next.requestFinished()
    next.requireOpen()
    check(!cancelled.interrupt(UsbAudioFocusInterruption.LOST))
    next.requireOpen()
    next.close()
    check(next.takeRelease())
    check(!next.takeRelease())
    println("USB audio focus checks passed.")
}
