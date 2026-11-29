package cn.zbzs.liveassistant

fun main() {
    val connecting = playbackNotificationContent(connected = false, usbReady = false, armed = false, leaseReady = false)
    check("连接" in connecting.summary)
    val usb = playbackNotificationContent(connected = true, usbReady = false, armed = false, leaseReady = false)
    check("USB" in usb.summary && "回送" in usb.detail)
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
