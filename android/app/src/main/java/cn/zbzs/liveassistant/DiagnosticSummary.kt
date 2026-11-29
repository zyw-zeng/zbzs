package cn.zbzs.liveassistant

import java.time.OffsetDateTime
import java.util.UUID

internal data class DiagnosticSummaryScene(val id: String, val source: String, val mode: String,
                                           val status: String, val generation: Long,
                                           val stopEvidence: SceneStopEvidence? = null)

internal val diagnosticSnapshotTimes = listOf(
    "as_of" to "快照时间", "last_device_at" to "最近设备信号", "last_comment_at" to "最近评论", "last_receipt_at" to "最近设备回执",
)

internal val diagnosticTraceTimes = listOf(
    "source_at" to "平台评论时间", "received_at" to "后端收到评论", "queued_at" to "任务入队",
    "generation_started_at" to "开始合成", "audio_ready_at" to "音频就绪", "dispatched_at" to "派发设备",
    "accepted_at" to "设备接单回执", "playing_at" to "设备起播回执", "completed_at" to "设备完成回执",
)

private fun diagnosticUtcTime(value: String): String? =
    runCatching { OffsetDateTime.parse(value).toInstant().toString() }.getOrNull()

internal fun diagnosticTaskStateLabel(status: String, completedAt: String): String? = when (status) {
    "" -> null
    "queued" -> "等待合成"
    "generating" -> "合成中"
    "ready" -> "音频就绪"
    "dispatched" -> "已发给设备"
    "accepted" -> "设备已接单"
    "playing" -> "设备送音中"
    "completed" -> if (diagnosticUtcTime(completedAt) == null) "已完成，完成回执待核对" else "已完成"
    "expired" -> "已过期"
    "stopped" -> "已停止"
    "failed" -> "失败"
    else -> status
}

internal fun diagnosticSourceStateLabel(state: String): String = when (state) {
    "connected" -> "采集源已连接"
    "starting" -> "采集源连接中"
    "expired" -> "采集源信号已过期"
    "inactive" -> "采集源未运行"
    "fixture" -> "使用模拟评论源"
    else -> "采集源状态未知"
}

internal fun diagnosticDeviceStateLabel(state: String): String = when (state) {
    "online" -> "设备在线"
    "stale" -> "设备信号已过期"
    "missing" -> "未收到设备信号"
    "revoked" -> "设备已停用"
    else -> "设备状态未知"
}

internal fun diagnosticId(value: String): String? = runCatching { UUID.fromString(value).toString() }
    .getOrNull()?.takeIf { it.equals(value, ignoreCase = true) }

private val platformSceneNumber = Regex("[0-9]{1,30}")

internal fun diagnosticCommentEvidenceText(sceneId: String, eventId: String, receivedAt: String,
                                           platformSceneId: String = ""): String? {
    val scene = diagnosticId(sceneId) ?: return null
    val event = diagnosticId(eventId) ?: return null
    val time = diagnosticUtcTime(receivedAt) ?: return null
    return buildList {
        add("弹幕证据（时间为 UTC）")
        add("业务场次编号 $scene")
        if (platformSceneNumber.matches(platformSceneId)) add("抖音平台场次编号 $platformSceneId")
        add("事件 ID $event")
        add("后端收到评论 $time")
    }.joinToString("\n")
}

internal fun diagnosticSummaryCurrent(accepted: DiagnosticSummaryScene?, current: DiagnosticSummaryScene?): Boolean =
    accepted != null && accepted == current

private val commentOutcomeLabels = listOf(
    "played" to "已完成送音", "pending" to "处理中", "unplayed" to "任务未完成",
    "protected" to "保护转人工", "unmatched" to "无可用答复", "handoff" to "其他转人工", "ignored" to "仅记录及其他",
)

internal fun diagnosticCommentOutcomeLines(sceneSource: String, reportedSource: String,
                                           count: (String) -> Long?): List<String>? {
    if (sceneSource != reportedSource) return null
    val sourceLabel = when (sceneSource) {
        "douyinlive" -> "抖音评论源"
        "fixture" -> "本地联调数据"
        else -> return null
    }
    val received = count("received")?.takeIf { it >= 0 } ?: return null
    var remaining = received
    val outcomes = commentOutcomeLabels.map { (key, label) ->
        val value = count(key)?.takeIf { it in 0..remaining } ?: return null
        remaining -= value
        "$label $value"
    }
    if (remaining != 0L) return null
    return listOf(
        "$sourceLabel · 收到 $received 条", outcomes.take(3).joinToString(" · "), outcomes.drop(3).joinToString(" · "),
        "已完成送音按设备完成回执统计。观众端听音请查看独立听音记录。",
    )
}

internal fun diagnosticReportTaskId(accepted: DiagnosticSummaryScene?, current: DiagnosticSummaryScene?,
                                    trace: ((String) -> String?)?): String? {
    if (current?.mode != "attended" || !diagnosticSummaryCurrent(accepted, current) || trace == null) return null
    val deliveryTimes = listOf("dispatched_at", "accepted_at", "playing_at", "completed_at")
    if (deliveryTimes.none { trace(it)?.let(::diagnosticUtcTime) != null }) return null
    return trace("task_id")?.let(::diagnosticId)
}

internal fun diagnosticSummaryText(scene: DiagnosticSummaryScene, snapshot: (String) -> String,
                                   trace: ((String) -> String)?): String? {
    val sceneId = diagnosticId(scene.id) ?: return null
    if (diagnosticUtcTime(snapshot("as_of")) == null) return null
    val source = when (scene.source) {
        "douyinlive" -> "抖音评论源"
        "fixture" -> "本地联调"
        else -> "未知"
    }
    val mode = when (scene.mode) {
        "shadow" -> "影子观察"
        "attended" -> "值守播报"
        else -> "未知"
    }
    val status = when (scene.status) {
        "ready" -> "待启动"
        "starting" -> "正在核验开播"
        "active" -> "正在助播"
        "paused" -> "已暂停"
        "stopping" -> "正在结束"
        "ended" -> "已结束"
        "failed" -> "场次启动失败"
        "interrupted" -> "场次中断"
        else -> "未知"
    }
    return buildList {
        add("场次诊断摘要（时间为 UTC）")
        add("业务场次编号 $sceneId")
        add("来源 $source · 模式 $mode · 场次状态 $status")
        scene.stopEvidence?.let { add("停声确认 ${it.label}") }
        add("${diagnosticSourceStateLabel(snapshot("source_state"))} · ${diagnosticDeviceStateLabel(snapshot("device_state"))}")
        when (snapshot("usb_ready")) {
            "true" -> add("USB 已报告就绪")
            "false" -> add("USB 未就绪")
        }
        diagnosticSnapshotTimes.forEach { (key, label) -> diagnosticUtcTime(snapshot(key))?.let { add("$label $it") } }
        if (trace != null) diagnosticId(trace("event_id"))?.let { eventId ->
            add("事件 ID $eventId")
            diagnosticId(trace("task_id"))?.let { add("任务 ID $it") }
            diagnosticTraceTimes.forEach { (key, label) -> diagnosticUtcTime(trace(key))?.let { add("$label $it") } }
        }
    }.joinToString("\n")
}
