package cn.zbzs.liveassistant

fun main() {
    fun access(permission: Boolean, app: Boolean, channel: Boolean?) =
        playbackNotificationAccess(permissionGranted = permission, appEnabled = app, channelEnabled = channel)
    check(access(false, true, true) == PlaybackNotificationAccess.PERMISSION_DENIED)
    check(access(false, false, null) == PlaybackNotificationAccess.PERMISSION_DENIED)
    check(access(true, false, true) == PlaybackNotificationAccess.APP_DISABLED)
    check(access(true, true, false) == PlaybackNotificationAccess.CHANNEL_DISABLED)
    check(access(true, true, null) == PlaybackNotificationAccess.CHANNEL_PENDING)
    check(access(true, true, true) == PlaybackNotificationAccess.SETTINGS_ENABLED)
    check(PlaybackNotificationAccess.entries.filter { it.offersSettings } == listOf(
        PlaybackNotificationAccess.PERMISSION_DENIED, PlaybackNotificationAccess.APP_DISABLED,
        PlaybackNotificationAccess.CHANNEL_DISABLED))
    check(PlaybackNotificationAccess.SETTINGS_ENABLED.label.contains("系统设置"))
    check("本机急停" in PLAYBACK_NOTIFICATION_FALLBACK)
    check(PLAYBACK_NOTIFICATION_CHANNEL == "usb_playback")

    val connecting = playbackNotificationContent(connected = false, usbReady = false, armed = false, leaseReady = false)
    check("连接" in connecting.summary)
    val usb = playbackNotificationContent(connected = true, usbReady = false, armed = false, leaseReady = false)
    check("USB" in usb.summary && "回送" in usb.detail)
    val usbPaused = checkNotNull(playbackSceneNotice("paused", "usb_unavailable"))
    for (hint in listOf(usb.detail, usbPaused.detail)) {
        val ordered = listOf("关闭设备通道", "释放麦克风", "验证 USB 麦克风回送", "重新连接", "手动恢复")
        check(ordered.zipWithNext().all { (first, next) -> hint.indexOf(first) in 0 until hint.indexOf(next) })
    }

    fun step(open: Boolean, connected: Boolean, verified: Boolean, canConnect: Boolean = true) =
        usbRecoveryStep(channelOpen = open, connected = connected, usbVerified = verified, canConnect = canConnect)
    check(step(true, true, false) == UsbRecoveryStep.CLOSE_CHANNEL)
    check(step(true, false, false) == UsbRecoveryStep.CLOSE_CHANNEL)
    check(step(false, false, false) == UsbRecoveryStep.VERIFY_LOOPBACK)
    check(step(false, false, true) == UsbRecoveryStep.CONNECT_CHANNEL)
    check(step(true, false, true) == UsbRecoveryStep.CONNECTING)
    check(step(true, true, true) == UsbRecoveryStep.READY)
    check(step(false, false, true, canConnect = false) == UsbRecoveryStep.OFFLINE_CHECK)
    check(step(false, false, false, canConnect = false) == UsbRecoveryStep.OFFLINE_CHECK)
    val waiting = playbackNotificationContent(connected = true, usbReady = true, armed = false, leaseReady = true)
    check("手动" in waiting.detail)
    check(playbackNotificationContent(true, true, false, false, PLAYBACK_USB_CHECK) == waiting)
    check(playbackNotificationContent(true, true, false, false, PLAYBACK_LEASE_EXPIRED) == PLAYBACK_LEASE_EXPIRED)
    check(playbackNotificationContent(false, false, false, false, PLAYBACK_LINK_LOST) == PLAYBACK_LINK_LOST)
    check("重新连接" in PLAYBACK_LINK_LOST.detail && "手动恢复" in PLAYBACK_LINK_LOST.detail)
    check(playbackNotificationContent(false, false, false, false, PLAYBACK_LOGIN_CHECK) == PLAYBACK_LOGIN_CHECK)
    check(playbackNotificationContent(true, true, true, false).summary !=
        playbackNotificationContent(true, true, true, true).summary)

    val pause = checkNotNull(playbackSceneNotice("paused", "source_lease_expired"))
    check("暂停" in pause.summary && "评论源" in pause.summary && "抖音" in pause.detail)
    check(playbackNotificationContent(true, true, false, false, pause) == pause)
    val protectedPause = checkNotNull(playbackSceneNotice("paused", "reply_policy_blocked"))
    check("回复保护" in protectedPause.summary && "旧任务" in protectedPause.summary &&
        "开播检查" in protectedPause.detail && "手动恢复" in protectedPause.detail)
    check(playbackSceneNotice("paused", "PRIVATE_TEXT")?.summary?.contains("PRIVATE_TEXT") == false)
    check(playbackSceneNotice("active", "source_lease_expired") == null)
    check(playbackSceneNotice("idle", "source_lease_expired") == null)
    check(playbackSceneNotice("ended", "user_stopped")?.summary?.contains("已结束") == true)
    check(playbackNotificationContent(true, true, false, false) ==
        playbackNotificationContent(true, true, false, false))
    println("Playback notification checks passed.")
}
