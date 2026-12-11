package cn.zbzs.liveassistant

internal const val PLAYBACK_NOTIFICATION_CHANNEL = "usb_playback"
internal const val PLAYBACK_NOTIFICATION_FALLBACK = "也可在直播页使用「本机急停」。"

internal enum class PlaybackNotificationAccess(val label: String, val offersSettings: Boolean = false) {
    PERMISSION_DENIED("通知权限未授权", true),
    APP_DISABLED("应用通知已关闭", true),
    CHANNEL_DISABLED("「直播送音」通知类别已关闭", true),
    CHANNEL_PENDING("首次连接设备通道后再核对"),
    SETTINGS_ENABLED("系统设置允许通知"),
}

internal fun playbackNotificationAccess(permissionGranted: Boolean, appEnabled: Boolean,
                                        channelEnabled: Boolean?): PlaybackNotificationAccess = when {
    !permissionGranted -> PlaybackNotificationAccess.PERMISSION_DENIED
    !appEnabled -> PlaybackNotificationAccess.APP_DISABLED
    channelEnabled == false -> PlaybackNotificationAccess.CHANNEL_DISABLED
    channelEnabled == null -> PlaybackNotificationAccess.CHANNEL_PENDING
    else -> PlaybackNotificationAccess.SETTINGS_ENABLED
}

internal data class PlaybackNotice(val summary: String, val detail: String)

internal val PLAYBACK_LINK_LOST = PlaybackNotice("设备通道已断开 · 已停声",
    "请检查网络和设备通道，重新连接后核对场次并手动恢复。")
internal val PLAYBACK_LOGIN_CHECK = PlaybackNotice("设备通道暂不可用",
    "请打开直播助手核对登录和网络状态。")
internal val PLAYBACK_USB_CHECK = PlaybackNotice("USB 回送待验证", USB_RECOVERY_GUIDANCE)
internal val PLAYBACK_LEASE_EXPIRED = PlaybackNotice("播放租约已到期 · 已停声",
    "请打开直播页核对场次和设备状态，再手动恢复。")
internal val PLAYBACK_STOP_REVIEW = PlaybackNotice("本机已停止送音",
    "请打开直播页核对场次状态。需要继续助播时请手动确认。")

internal fun playbackNotificationContent(connected: Boolean, usbReady: Boolean, armed: Boolean, leaseReady: Boolean,
                                        issue: PlaybackNotice? = null): PlaybackNotice =
    issue?.takeUnless { it == PLAYBACK_USB_CHECK && usbReady } ?: when {
        !connected -> PlaybackNotice("正在连接设备通道", "请等待连接完成，或打开直播页检查 USB 送音区。")
        !usbReady -> PLAYBACK_USB_CHECK
        !armed -> PlaybackNotice("设备已连接 · 等待手动操作", "请打开直播页检查并手动开始或恢复助播。")
        !leaseReady -> PlaybackNotice("设备已就绪 · 等待场次开场", "开场状态可在直播页查看。")
        else -> PlaybackNotice("设备通道正常 · 已启用送音", "需要立即停声时，可使用本机急停。")
    }

internal fun playbackSceneNotice(status: String, reasonCode: String): PlaybackNotice? {
    val label = when (status) {
        "paused" -> "助播已暂停"
        "stopping" -> "场次正在结束"
        "ended" -> "场次已结束"
        "failed" -> "场次启动失败"
        "interrupted" -> "场次已中断"
        else -> return null
    }
    val guidance = sceneRecoveryGuidance(status, reasonCode) ?: return null
    return PlaybackNotice("$label · ${guidance.reason}", guidance.check)
}
