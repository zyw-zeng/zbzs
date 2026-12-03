package cn.zbzs.liveassistant

import java.net.URLEncoder
import java.time.Instant
import java.time.OffsetDateTime
import java.time.ZoneId
import java.time.format.DateTimeFormatterBuilder
import java.time.temporal.ChronoField
import java.util.Locale

internal fun <Scope : Any> selectedLiveRoomId(authorizedIds: List<String>, defaultId: String, scope: Scope?,
                                            temporary: Pair<Scope, String>?): String {
    val selectedId = temporary?.takeIf { it.first === scope }?.second
    return when {
        selectedId != null && selectedId in authorizedIds -> selectedId
        defaultId in authorizedIds -> defaultId
        else -> authorizedIds.firstOrNull().orEmpty()
    }
}

internal fun <Scope : Any> consumeLiveRoomChoice(current: Pair<Scope, String>?, prepared: Pair<Scope, String>?,
                                               scope: Scope, acceptedRoomId: String?): Pair<Scope, String>? =
    current?.takeUnless { it === prepared && it.first === scope && it.second == acceptedRoomId }

internal data class LiveStartTarget(val roomId: String, val mode: String, val narrationEnabled: Boolean,
                                    val sessionId: String? = null) {
    val attended: Boolean get() = mode == "attended"

    fun path(deviceId: String, plannedMinutes: Int? = null): String = buildString {
        append("app/rooms/${URLEncoder.encode(roomId, "UTF-8")}/start-readiness")
        append("?mode=$mode&narration_enabled=$narrationEnabled")
        if (deviceId.isNotEmpty()) {
            append("&device_id=${URLEncoder.encode(deviceId, "UTF-8")}")
            if (sessionId != null) append("&session_id=${URLEncoder.encode(sessionId, "UTF-8")}")
        }
        if (plannedMinutes != null) append("&planned_minutes=$plannedMinutes")
    }
}

private val beijingCutoff = DateTimeFormatterBuilder().appendPattern("uuuu-MM-dd HH:mm:ss")
    .appendFraction(ChronoField.NANO_OF_SECOND, 0, 9, true).toFormatter(Locale.ROOT)
    .withZone(ZoneId.of("Asia/Shanghai"))

private fun startReadinessInstant(value: String?): Instant? = value?.let {
    runCatching { OffsetDateTime.parse(it).toInstant() }.getOrNull()
}

internal fun currentStartReadinessTime(target: LiveStartTarget, roomId: String, mode: String, asOf: String,
                                       lastAccepted: Instant?): Instant? {
    if (target.roomId != roomId || target.mode != mode) return null
    return startReadinessInstant(asOf)?.takeIf { lastAccepted == null || !it.isBefore(lastAccepted) }
}

internal fun liveStartPlannedMinutes(value: String): Int? = value.trim().toIntOrNull()?.takeIf { it > 0 }

internal fun startReadinessPlanText(asOf: Instant, requestedMinutes: Int, returnedMinutes: Any?,
                                   field: (String) -> String?): String? {
    val minutes = when (returnedMinutes) {
        is Int -> returnedMinutes.toLong()
        is Long -> returnedMinutes
        else -> return null
    }
    if (requestedMinutes <= 0 || minutes != requestedMinutes.toLong()) return null
    val startsAt = startReadinessInstant(field("starts_at")) ?: return null
    val endsAt = startReadinessInstant(field("ends_at")) ?: return null
    val expectedEnd = runCatching { asOf.plusSeconds(requestedMinutes.toLong() * 60) }.getOrNull()
    if (startsAt != asOf || endsAt != expectedEnd) return null
    val coverage = when (field("coverage")) {
        "covered" -> "授权覆盖计划时长"
        "expires_by_plan_end" -> "授权在计划结束时或之前到期"
        "unavailable" -> "暂无法确认授权能否覆盖计划时长"
        else -> return null
    }
    return runCatching {
        "$coverage · $requestedMinutes 分钟\n起算  ${beijingCutoff.format(startsAt)}\n" +
            "预计结束  ${beijingCutoff.format(endsAt)}（北京时间）"
    }.getOrNull()
}

internal fun startAuthorizationWindowText(asOf: Instant, field: (String) -> String?): String? {
    val accountUntil = startReadinessInstant(field("account_valid_until")) ?: return null
    val roomUntil = field("room_valid_until")?.takeIf(String::isNotEmpty)?.let {
        startReadinessInstant(it) ?: return null
    }
    val effectiveUntil = startReadinessInstant(field("effective_valid_until")) ?: return null
    val expectedUntil = if (roomUntil != null && roomUntil.isBefore(accountUntil)) roomUntil else accountUntil
    val factor = when {
        accountUntil == roomUntil -> "both"
        expectedUntil == accountUntil -> "account"
        else -> "room"
    }
    if (effectiveUntil != expectedUntil || !effectiveUntil.isAfter(asOf) || field("limiting_factor") != factor) return null
    val cause = when (factor) {
        "room" -> "房间授权"
        "both" -> "账号资格与房间授权（同一时刻）"
        else -> "账号资格"
    }
    val cutoff = runCatching { beijingCutoff.format(effectiveUntil) }.getOrNull() ?: return null
    return "本次模式授权截止  $cutoff（北京时间）\n限制来源  $cause"
}

internal fun liveStartAuthorizationProblem(status: String?, attended: Boolean, readyDraft: Boolean = false,
                                           resuming: Boolean = false): String? = when {
    status == "missing" -> "该房间暂无有效授权。请联系管理员，授权更新后刷新开播检查。"
    status != "playback_forbidden" || !attended -> null
    readyDraft -> "该房间目前只获准影子观察。要改用影子观察，请先结束待启动的值守场次，再重新选择模式。授权更新后也可刷新开播检查。"
    resuming -> "当前场次暂无值守播报权限。请联系管理员，授权更新后刷新开播检查再恢复。"
    else -> "该房间目前只获准影子观察。请取消后改选影子观察，或等待授权更新后刷新开播检查。"
}

internal fun liveStartOccupancyProblem(status: String?, previousProblem: String? = null): String? = when (status) {
    "available" -> null
    "room_busy" -> "该房间仍有助播场次占用。请在原场控设备结束旧场，或请管理员核对。若正在等候停声，请等旧场结束后刷新。"
    "device_busy" -> "这台设备仍有助播场次占用。请返回直播页结束旧场。若正在等候停声，请等旧场结束后刷新。"
    else -> previousProblem
}

private val startChecks = mapOf(
    "room_authorization" to mapOf(
        "valid" to "房间授权 · 有效",
        "missing" to "房间授权 · 无有效授权，请联系管理员。",
        "playback_forbidden" to "房间授权 · 暂无值守播报权限，可选择影子观察。",
    ),
    "source" to mapOf(
        "configured" to "评论源 · 服务端已配置，助播开场时核对抖音场次。",
        "fixture" to "评论源 · 本地联调，使用模拟评论。",
        "missing" to "评论源 · 服务端尚未配置，请联系管理员。",
    ),
    "timestamp" to mapOf(
        "configured" to "评论时间 · 服务端已配置校验规则。",
        "missing" to "评论时间 · 尚未配置校验规则，请联系管理员或改用影子观察。",
        "not_required" to "",
    ),
    "worker" to mapOf(
        "online" to "后台进程 · 近期在线",
        "offline" to "后台进程 · 暂无在线上报，请联系管理员。",
        "not_required" to "",
    ),
    "tts" to mapOf(
        "configured" to "语音合成 · 后台已上报配置",
        "not_configured" to "语音合成 · 暂未确认后台配置，请联系管理员。",
        "not_required" to "",
    ),
    "voice" to mapOf(
        "ready" to "默认音色 · 已启用",
        "missing" to "默认音色 · 不可用。$CHECK_DEFAULT_VOICE",
        "not_required" to "",
    ),
    "device" to mapOf(
        "usb_ready" to "服务端设备状态 · 已收到 USB 就绪上报",
        "usb_unready" to "服务端设备状态 · USB 待就绪，请检查设备页。",
        "offline" to "服务端设备状态 · 心跳待确认，请在设备页检查连接。",
        "revoked" to "服务端设备状态 · 安装实例已停用，请联系负责人。",
        "unregistered" to "服务端设备状态 · 未登记，请前往设备页。",
        "not_required" to "",
    ),
    "narration" to mapOf(
        "ready" to "空闲讲解 · 已发布讲解话术",
        "missing" to "空闲讲解 · 暂无可用稿件，请检查发布状态或关闭此选项。",
        "not_requested" to "",
    ),
)

internal fun liveStartReadinessLines(status: (String) -> String?, authorizationProblem: String? = null): List<String>? =
    buildList {
        for ((key, values) in startChecks) {
            val line = values[status(key)] ?: return null
            if (key == "room_authorization" && authorizationProblem != null) add("房间授权 · $authorizationProblem")
            else if (line.isNotEmpty()) add(line)
        }
        val occupancy = status("occupancy")
        val occupancyLine = when (occupancy) {
            "available" -> "暂无冲突"
            "not_checked" -> "服务端未核对，请检查房间授权与设备状态。"
            else -> liveStartOccupancyProblem(occupancy)
        }
        if (occupancyLine != null) add("场次占用 · $occupancyLine")
    }

internal fun liveStartDeviceProblem(attended: Boolean, connected: Boolean, usbVerified: Boolean): String? = when {
    !attended -> null
    !usbVerified -> "请按设备页提示完成 USB 麦克风回送测试。"
    !connected -> "请在设备页连接设备通道。"
    else -> null
}
