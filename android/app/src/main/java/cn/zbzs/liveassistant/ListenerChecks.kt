package cn.zbzs.liveassistant

import java.security.MessageDigest
import java.time.LocalDateTime
import java.time.OffsetDateTime
import java.time.ZoneId
import java.time.ZoneOffset
import java.time.format.DateTimeFormatter
import java.time.format.ResolverStyle
import java.util.Base64
import java.util.UUID

internal data class ListenerObservation(val result: String, val observedAt: String, val delayMs: Int?,
                                       val deviceLabel: String = "", val note: String = "")

internal data class ListenerTerminalReceipt(val status: String, val receivedAt: String, val errorCode: String)

internal data class ListenerTaskSnapshot(val taskId: String, val kind: String, val status: String,
                                         val dispatchedAt: String, val deviceCompletedAt: String,
                                         val latestCheck: ListenerObservation?, val checkCount: Int,
                                         val deviceTerminalReceipt: ListenerTerminalReceipt? = null)

internal data class ListenerTaskText(val taskId: String, val heading: String, val lines: List<String>)

private fun terminalReceiptText(receipt: ListenerTerminalReceipt, localTime: (String) -> String?): String? {
    val at = localTime(receipt.receivedAt) ?: return null
    val status = when (receipt.status) {
        "completed" -> "已完成送音"
        "stopped" -> "已停止送音"
        "failed" -> "送音失败"
        "expired" -> "任务已过期"
        else -> return null
    }
    val reason = when (receipt.status to receipt.errorCode) {
        "stopped" to "stopped" -> "设备中止任务"
        "stopped" to "locally_disarmed" -> "设备未启用送音"
        "stopped" to "already_started" -> "设备此前已启动过该任务"
        "stopped" to "audio_focus_lost" -> "系统音频焦点中断"
        "stopped" to "audio_focus_unavailable" -> "未取得系统音频焦点"
        "failed" to "device_busy" -> "设备正在处理其他播报"
        "failed" to "media_or_usb_error" -> "音频读取或 USB 输出异常"
        "expired" to "expired" -> "超过可送音期限"
        else -> null
    }
    return listOfNotNull("设备终态回执", status, at, reason).joinToString(" · ")
}

internal fun listenerTaskText(task: ListenerTaskSnapshot, localTime: (String) -> String?): ListenerTaskText? {
    val id = diagnosticId(task.taskId) ?: return null
    val kind = when (task.kind) {
        "reply" -> "回复"
        "narration" -> "讲解"
        else -> return null
    }
    val status = when (task.status) {
        "queued" -> "等待合成"
        "generating" -> "合成中"
        "ready" -> "音频就绪"
        "dispatched" -> "已发给设备"
        "accepted" -> "设备已接单"
        "playing" -> "设备送音中"
        "completed" -> "已完成"
        "expired" -> "已过期"
        "stopped" -> "已停止"
        "failed" -> "失败"
        else -> "未知"
    }
    val receipt = task.deviceTerminalReceipt?.let { terminalReceiptText(it, localTime) }
        ?: localTime(task.deviceCompletedAt)?.let { "设备完成回执 · $it" }
        ?: "设备终态回执 · 暂无记录"
    val observation = task.latestCheck
    val heard = when (observation?.result) {
        null -> "暂无人工听音记录"
        "audible" -> "听到"
        "partial" -> "听到部分语音"
        "not_audible" -> "未听到"
        else -> "记录结果无法确认"
    }
    val observedAt = observation?.observedAt?.let(localTime)
    val delay = observation?.takeIf { it.result == "audible" || it.result == "partial" }
        ?.delayMs?.takeIf { it >= 0 }
    return ListenerTaskText(id, "$kind · 任务状态 $status", buildList {
        localTime(task.dispatchedAt)?.let { add("任务下发 · $it") }
        add(receipt)
        add(listOfNotNull("观众听音 · $heard", observedAt?.let { "观测时间 $it" }, delay?.let { "人工记录延迟 $it ms" })
            .joinToString(" · "))
        observation?.deviceLabel?.takeIf(String::isNotBlank)?.let { add("收听设备  $it") }
        observation?.note?.takeIf(String::isNotBlank)?.let { add("备注  $it") }
        if (task.checkCount > 0) add("人工听音记录 ${task.checkCount} 次")
    })
}

internal fun listenerCheckReadError(status: Int?, code: String): String = when {
    status == 401 -> "登录已失效，请重新登录。"
    status == 403 -> "当前账号无权查看此场次的听音记录。"
    status == 404 && code == "listener_task_not_found" -> "未找到本场次内已派发的该任务。"
    status == 404 && code == "session_not_found" -> "此场次已不可用。"
    status == 405 || status == 404 && code == "http_error" -> "当前服务暂未提供观众端听音记录。"
    else -> "暂时无法读取观众端听音记录，请重试。"
}

internal val listenerResults = linkedMapOf("audible" to "听到", "partial" to "听到部分语音", "not_audible" to "未听到")
private val listenerLocalTimePattern = Regex("[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}")
private val listenerLocalTime = DateTimeFormatter.ofPattern("uuuu-MM-dd HH:mm").withResolverStyle(ResolverStyle.STRICT)

internal data class ListenerRegistration(val taskId: String, val result: String, val observedAt: String?,
                                         val delayMs: Int?, val deviceLabel: String?, val note: String?)

internal fun normalizeListenerRegistration(taskId: String, result: String, date: String, delay: String,
                                           deviceLabel: String, note: String, zone: ZoneId): ListenerRegistration {
    val id = requireNotNull(diagnosticId(taskId)) { "任务编号无效，请重新读取任务。" }
    require(result in listenerResults) { "请选择听音结果。" }
    val observedAt = date.trim().takeIf(String::isNotEmpty)?.let { text ->
        val local = requireNotNull(text.takeIf(listenerLocalTimePattern::matches)?.let {
            runCatching { LocalDateTime.parse(it, listenerLocalTime) }.getOrNull()?.takeIf { time -> time.year in 1..9999 }
        }) { "观察时间格式为 YYYY-MM-DD HH:mm，请核对日期与时间。" }
        val offset = requireNotNull(zone.rules.getValidOffsets(local).singleOrNull()) {
            "该观察时间在手机时区不存在或对应两个时刻，请核对后重填。"
        }
        val utc = local.atOffset(offset).withOffsetSameInstant(ZoneOffset.UTC)
        require(utc.year in 1..9999) { "换算成 UTC 后的观察时间超出范围。" }
        utc.toInstant().toString()
    }
    val delayMs = delay.trim().takeIf { it.isNotEmpty() && result != "not_audible" }?.let { text ->
        requireNotNull(text.toIntOrNull()?.takeIf { text.all { it in '0'..'9' } }) {
            "实测延迟须为 0 至 2147483647 的整数毫秒。"
        }
    }
    fun optionalText(value: String, max: Int, label: String): String? = value.trim().takeIf(String::isNotEmpty)?.also {
        require(it.codePointCount(0, it.length) <= max && '\u0000' !in it) { "$label 最多 $max 字且不能含空字符。" }
    }
    return ListenerRegistration(id, result, observedAt, delayMs,
        optionalText(deviceLabel, 64, "收听设备说明"), optionalText(note, 240, "备注"))
}

internal class ListenerRegistrationWrites<Scope : Any> {
    data class Attempt(val fingerprint: String, val key: String)

    private var scope: Scope? = null
    private val keys = mutableMapOf<String, String>()
    private var inFlight: Attempt? = null

    fun begin(login: Scope, sceneId: String, payload: ListenerRegistration): Attempt? {
        if (scope !== login) {
            clear()
            scope = login
        }
        if (inFlight != null) return null
        val content = listOf(sceneId, payload.taskId, payload.result, payload.observedAt.orEmpty(),
            payload.delayMs?.toString().orEmpty(), payload.deviceLabel.orEmpty(), payload.note.orEmpty())
            .joinToString("") { "${it.length}:$it" }
        val fingerprint = Base64.getEncoder().encodeToString(MessageDigest.getInstance("SHA-256").digest(content.toByteArray()))
        val key = keys.getOrPut(fingerprint) { UUID.randomUUID().toString() }
        return Attempt(fingerprint, key).also { inFlight = it }
    }

    fun finish(attempt: Attempt, confirmed: Boolean, conflict: Boolean = false) {
        if (inFlight !== attempt) return
        inFlight = null
        if (confirmed || conflict) keys.remove(attempt.fingerprint)
    }

    fun clear() {
        scope = null
        keys.clear()
        inFlight = null
    }
}

internal fun listenerRegistrationConfirmed(
    payload: ListenerRegistration, delay: Any?, value: (String) -> String,
): Boolean {
    if (value("task_id") != payload.taskId || value("result") != payload.result ||
        diagnosticId(value("id")) == null || delay != payload.delayMs) return false
    val observed = runCatching { OffsetDateTime.parse(value("observed_at")).toInstant() }.getOrNull() ?: return false
    val recorded = runCatching { OffsetDateTime.parse(value("recorded_at")).toInstant() }.getOrNull() ?: return false
    return observed <= recorded && (payload.observedAt == null || observed.toString() == payload.observedAt)
}

internal fun listenerCheckWriteError(status: Int?, code: String): String = when {
    status == 401 -> "登录已失效，请重新登录。"
    status == 403 -> "当前账号无权登记此场次的听音记录。"
    status == 404 && code == "session_not_found" -> "此场次已不可用。"
    status == 404 && code == "listener_task_not_found" || status == 409 && code == "task_not_dispatched" ->
        "未找到本场次内已派发的该任务，请重新查询。"
    status == 405 || status == 404 && (code.isEmpty() || code == "http_error") ->
        "当前服务暂未提供手机听音登记。"
    status == 409 && code == "idempotency_conflict" -> "本次登记发生冲突。填写已保留，请核对已有记录后再提交。"
    status == 422 && code == "invalid_observed_at" -> "观察时间不能晚于登记时间。"
    status == 422 -> "登记内容有误，请核对填写项。"
    status == null || status == 408 || status >= 500 -> "登记结果待核对。请保持相同内容重试。"
    else -> "暂时无法登记听音，请稍后重试。"
}
