package cn.zbzs.liveassistant

internal enum class SceneCheckControl(val action: String, val confirmationLabel: String) {
    START("start", "确认启动助播"),
    RESUME("resume", "确认恢复助播"),
}

internal fun sceneStartCheckAllowed(status: String, control: SceneCheckControl?, transferWaiting: Boolean): Boolean = when (control) {
    null -> status == "ready" || status == "paused"
    SceneCheckControl.START -> status == "ready"
    SceneCheckControl.RESUME -> status == "paused" && !transferWaiting
}

internal class SceneEndConfirmation<Scope : Any>(private val scope: Scope, private val visit: Long,
                                                 private val scene: PlaybackScene, private val installationId: String,
                                                 private val stopVersion: Int) {
    fun matches(currentScope: Scope?, currentVisit: Long?, current: LocalSceneIdentity?, generation: Long,
                localDeviceId: String, currentStopVersion: Int): Boolean =
        current != null && scope === currentScope && visit == currentVisit && stopVersion == currentStopVersion &&
            scene.id.isNotEmpty() && scene.id == current.id && scene.generation >= 0 && scene.generation == generation &&
            installationId == localDeviceId && sceneUsesLocalDevice(localDeviceId, current.deviceId) &&
            current.maySendControls() && current.status != "stopping"
}

private val activatingSceneStates = setOf("starting", "active")

internal data class SceneActivationApproval(val stopVersion: Int, val connectionVersion: Long?) {
    fun matches(currentStopVersion: Int, currentConnectionVersion: Long): Boolean =
        stopVersion == currentStopVersion && (connectionVersion == null || connectionVersion == currentConnectionVersion)

    fun requireCurrent(currentStopVersion: Int, currentConnectionVersion: Long): Boolean {
        if (!matches(currentStopVersion, currentConnectionVersion)) throw SceneActivationCancelled()
        return true
    }
}

// A local rejection before sending is distinct from a failed or missing HTTP response.
internal class SceneActivationCancelled : IllegalStateException("本次开播或恢复确认已失效，请核对场次和设备后重新确认。")

internal fun sceneActivationOutcomeUnknown(action: String, httpStatus: Int?): Boolean =
    (action == "start" || action == "resume") && (httpStatus == null || httpStatus == 408 || httpStatus in 500..599)

internal fun narrationControlNotice(action: String, status: String, enabled: Boolean?, reasonCode: String): String? {
    val requested = when (action) {
        "narration_on" -> true
        "narration_off" -> false
        else -> return null
    }
    if (status == "paused" && reasonCode == "narration_changed") {
        return "空闲讲解稿已撤回或变更，本场已暂停。请在「回复 → 空闲讲解稿」核对本直播间的发布稿。"
    }
    if (status != "active") return "本场当前未在助播，请核对场次状态。"
    if (enabled == null) return "暂无法确认本场空闲讲解状态，请刷新场次。"
    if (enabled != requested) {
        val current = if (enabled) "开启" else "关闭"
        return "空闲讲解状态已变化，当前为$current。请核对后再操作。"
    }
    return if (enabled) "已开启空闲讲解" else "已关闭空闲讲解。若有讲解正在播，可播完这一句。"
}

internal fun localPlaybackRecovery(mode: String, phase: String, armed: Boolean): String? =
    if (mode == "attended" && phase in activatingSceneStates && !armed) {
        "先点「暂停助播」，核对设备后，再点「恢复助播」并确认。"
    } else null

internal fun sceneActivationResultMayArm(requested: LocalSceneIdentity, generation: Long,
                                        result: LocalSceneIdentity, resultGeneration: Long, mode: String): Boolean =
    requested.id.isNotEmpty() && requested.id == result.id && sceneUsesLocalDevice(requested.deviceId, result.deviceId) &&
        generation in 0 until Long.MAX_VALUE && resultGeneration == generation + 1 &&
        mode == "attended" && result.status in activatingSceneStates

internal data class SceneRecoveryGuidance(val reason: String, val check: String)

internal enum class SceneStopEvidence(val label: String) {
    WAITING("等待设备停声确认或保护时间结束"),
    DEVICE_ACK("设备已确认停声"),
    SERVER_ENDED("服务端已结束，暂无设备停声确认"),
    NO_RECORD("暂无设备停声确认记录"),
}

internal fun sceneStopEvidence(mode: String, status: String, confirmation: String, started: Boolean): SceneStopEvidence? {
    if (mode != "attended") return null
    return when (status) {
        "stopping" -> SceneStopEvidence.WAITING
        "ended" -> when (confirmation) {
            "device_ack" -> SceneStopEvidence.DEVICE_ACK
            "lease_expired" -> SceneStopEvidence.SERVER_ENDED
            else -> SceneStopEvidence.NO_RECORD.takeIf { started }
        }
        else -> null
    }
}

private const val CHECK_SOURCE = "在抖音核对所选房间的直播状态，请管理员检查评论源连接。"
private const val CHECK_DEVICE = "在「设备」核对通道连接和 USB 回送。如需复测，请按设备页提示操作。通道就绪后回到直播页手动恢复。"
internal const val CHECK_AUDIO_FOCUS = "结束通话或关闭占用音频的应用后，回到直播页核对场次和设备，再手动恢复。"
private const val CHECK_AUTHORIZATION = "请管理员核对商户有效期、所选房间的授权及当前模式。"
internal const val CHECK_DEFAULT_VOICE = "先在「我的」同步配置，再在「回复」选择并保存可用的默认音色。"

private val sceneRecoveryReasons = mapOf(
    "user_paused" to SceneRecoveryGuidance("操作员暂停助播", "确认可以继续助播后，打开开播检查，再手动恢复。"),
    "manual_takeover" to SceneRecoveryGuidance("已由人工接管", "确认人工接管结束，核对直播间与设备状态后再手动恢复。"),
    "user_stopped" to SceneRecoveryGuidance("操作员发起结束助播", "如需继续，先核对抖音直播状态，再准备新的助播场次。"),
    "backup_restored" to SceneRecoveryGuidance("系统从备份恢复，本场已中断", "在商户网页查看原场次记录。如需继续，请核对抖音直播间和设备，再手动启动新的助播场次。"),
    "device_transferred" to SceneRecoveryGuidance("场次已转到本机", "确认旧设备已停止送音，保护期结束后检查本机 USB 并手动恢复。"),
    "lease_expired" to SceneRecoveryGuidance("设备播报租约已过期", CHECK_DEVICE),
    "device_reconnected" to SceneRecoveryGuidance("设备通道已重连", CHECK_DEVICE),
    "device_heartbeat_timeout" to SceneRecoveryGuidance("设备心跳超时", CHECK_DEVICE),
    "device_disconnected" to SceneRecoveryGuidance("设备通道已断开", CHECK_DEVICE),
    "usb_unavailable" to SceneRecoveryGuidance("USB 音频暂不可用", USB_RECOVERY_GUIDANCE),
    "device_route_unavailable" to SceneRecoveryGuidance("设备音频路由不可用", USB_RECOVERY_GUIDANCE),
    "source_lease_expired" to SceneRecoveryGuidance("评论源租约已过期", CHECK_SOURCE),
    "source_disconnected" to SceneRecoveryGuidance("评论源已断开", CHECK_SOURCE),
    "source_ended" to SceneRecoveryGuidance("评论源报告直播已结束", "请在抖音核对。如已结束，结束本场助播，重新开播后再准备场次。"),
    "source_account_no_room" to SceneRecoveryGuidance("评论源未找到账号的直播间", "在抖音核对开播账号和房间，请管理员检查所选房间授权。"),
    "source_not_found" to SceneRecoveryGuidance("评论源未找到所选直播间", "核对直播间标识、开播状态和房间授权。"),
    "source_offline" to SceneRecoveryGuidance("评论源报告直播间离线", CHECK_SOURCE),
    "source_unavailable" to SceneRecoveryGuidance("评论源服务暂不可用", CHECK_SOURCE),
    "source_unknown" to SceneRecoveryGuidance("抖音直播状态待核对", CHECK_SOURCE),
    "platform_session_changed" to SceneRecoveryGuidance("抖音直播场次已变化", "确认抖音当前直播场次后，在 Android 准备新的助播场次。"),
    "audio_focus_lost" to SceneRecoveryGuidance("系统音频已中断，送音已停止", CHECK_AUDIO_FOCUS),
    "audio_focus_unavailable" to SceneRecoveryGuidance("系统音频暂不可用，送音已停止", CHECK_AUDIO_FOCUS),
    "access_revoked" to SceneRecoveryGuidance("助播访问权限已撤销", CHECK_AUTHORIZATION),
    "authorization_revoked" to SceneRecoveryGuidance("房间授权或当前模式权限已变化", CHECK_AUTHORIZATION),
    "android_logout" to SceneRecoveryGuidance("Android 已退出该登录会话", "重新登录后先核对直播间和设备状态。"),
    "disable" to SceneRecoveryGuidance("商户资格已停用", CHECK_AUTHORIZATION),
    "entitlement_shortened" to SceneRecoveryGuidance("商户有效期已调整", CHECK_AUTHORIZATION),
    "installation_revoked" to SceneRecoveryGuidance("此设备的助播资格已停用", "请负责人核对已登记的设备及当前场次。"),
    "reset-password" to SceneRecoveryGuidance("账号凭据已更新", "请使用新凭据重新登录，再核对直播间和设备状态。"),
    "password_changed" to SceneRecoveryGuidance("商户已修改密码", "使用新密码重新登录，再核对直播间和设备状态。"),
    "narration_changed" to SceneRecoveryGuidance("播报中的讲解稿已撤回或变更", "在回复页的「空闲讲解稿」核对已发布版本，再检查开播条件。"),
    "faq_withdrawn" to SceneRecoveryGuidance("播报中的常用回复已撤回或变更", "在回复页的「共享问答」核对已发布版本，再检查开播条件。"),
    "model_reply_invalidated" to SceneRecoveryGuidance("模型回复的授权或依据已变化", "核对模型辅助模式、房间授权及已发布的回复依据。"),
    "reply_policy_blocked" to SceneRecoveryGuidance("回复保护已停止旧任务", "处理需要人工跟进的评论，再通过开播检查手动恢复。"),
    "product_fact_changed" to SceneRecoveryGuidance("播报中的商品事实已撤回或变更", "在回复页的「商品事实」核对已发布版本，再检查开播条件。"),
    "voice_disabled" to SceneRecoveryGuidance("本场使用的音色已停用", "$CHECK_DEFAULT_VOICE 完成开播检查后手动恢复。"),
)

internal fun sceneRecoveryGuidance(status: String, reasonCode: String): SceneRecoveryGuidance? {
    val fallback = when (status) {
        "paused" -> "打开开播检查，核对所选房间、评论源和适用的设备状态。"
        "stopping" -> "等待原设备确认停声或保护时间结束。可打开场次诊断核对。"
        "ended", "failed", "interrupted" -> "打开场次诊断核对最后记录与抖音直播状态。"
        else -> return null
    }
    val identified = sceneRecoveryReasons[reasonCode]
    return if (status == "stopping" || identified == null) {
        SceneRecoveryGuidance(identified?.reason ?: "原因待核对", fallback)
    } else identified
}
