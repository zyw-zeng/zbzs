package cn.zbzs.liveassistant

import java.time.OffsetDateTime
import java.time.ZoneId

fun main() {
    val time = "2026-11-29T08:01:00Z"
    val id = "d1087739-3e5c-4e9d-8e55-b0928bc326e1"
    fun localTime(value: String) = runCatching { OffsetDateTime.parse(value).toLocalTime().toString() }.getOrNull()
    val completed = ListenerTaskSnapshot(id, "reply", "completed", time, time, null, 0)
    val waiting = checkNotNull(listenerTaskText(completed, ::localTime))
    check(waiting.taskId == id && "回复" in waiting.heading)
    check(waiting.lines.any { "设备完成回执" in it && "08:01" in it })
    check(waiting.lines.any { "暂无人工听音记录" in it })
    check(waiting.lines.none { it.startsWith("观众听音 · 听到") })

    val heard = completed.copy(kind = "narration", deviceCompletedAt = "", status = "dispatched",
        latestCheck = ListenerObservation("partial", time, 0, "另一部手机", "听到开头"), checkCount = 2)
    val narration = checkNotNull(listenerTaskText(heard, ::localTime))
    check("讲解" in narration.heading)
    check(narration.lines.any { it == "设备终态回执 · 暂无记录" })
    check(narration.lines.any { "听到部分语音" in it && "08:01" in it && "0 ms" in it })
    check(narration.lines.any { "2 次" in it })
    check("收听设备  另一部手机" in narration.lines && "备注  听到开头" in narration.lines)
    val audible = checkNotNull(listenerTaskText(heard.copy(latestCheck = ListenerObservation("audible", time, null)), ::localTime))
    check(audible.lines.any { it.startsWith("观众听音 · 听到 · 观测时间") })
    val missed = checkNotNull(listenerTaskText(heard.copy(latestCheck = ListenerObservation("not_audible", time, null)), ::localTime))
    check(missed.lines.any { "未听到" in it } && missed.lines.none { "ms" in it })
    val unknown = checkNotNull(listenerTaskText(heard.copy(latestCheck = ListenerObservation("private-error", time, null)), ::localTime))
    check(unknown.lines.any { "无法确认" in it } && unknown.lines.none { "private-error" in it })

    fun terminal(status: String, reason: String = "", receivedAt: String = time) = checkNotNull(listenerTaskText(
        heard.copy(status = "completed", deviceTerminalReceipt = ListenerTerminalReceipt(status, receivedAt, reason)),
        ::localTime))
    val missing = checkNotNull(listenerTaskText(completed.copy(deviceCompletedAt = ""), ::localTime))
    check(missing.heading.contains("任务状态 已完成") && missing.lines.contains("设备终态回执 · 暂无记录"))
    check(terminal("completed").lines.contains("设备终态回执 · 已完成送音 · 08:01"))
    check(terminal("stopped", "audio_focus_lost").lines.contains("设备终态回执 · 已停止送音 · 08:01 · 系统音频焦点中断"))
    check(terminal("failed", "device_busy").lines.contains("设备终态回执 · 送音失败 · 08:01 · 设备正在处理其他播报"))
    check(terminal("expired", "expired").lines.contains("设备终态回执 · 任务已过期 · 08:01 · 超过可送音期限"))
    check(terminal("stopped", "private-error").lines.contains("设备终态回执 · 已停止送音 · 08:01"))
    check(terminal("stopped", "device_busy").lines.contains("设备终态回执 · 已停止送音 · 08:01"))
    check(terminal("stopped", receivedAt = "invalid-time").lines.contains("设备终态回执 · 暂无记录"))
    val legacyFallback = checkNotNull(listenerTaskText(
        completed.copy(deviceTerminalReceipt = ListenerTerminalReceipt("unknown", time, "")), ::localTime))
    check(legacyFallback.lines.contains("设备完成回执 · 08:01"))
    check(listenerTaskText(completed.copy(taskId = "raw-private-text"), ::localTime) == null)
    check(listenerCheckReadError(404, "listener_task_not_found").contains("本场次"))
    check(listenerCheckReadError(405, "private") == listenerCheckReadError(404, "http_error"))

    fun registration(result: String = "audible", date: String = "", delay: String = "",
                     label: String = "", note: String = "", zone: String = "Asia/Shanghai") =
        normalizeListenerRegistration(id, result, date, delay, label, note, ZoneId.of(zone))
    val recorded = registration(date = " 2026-11-29 16:01 ", delay = " 000 ", label = "  另一部手机 ", note = " 客厅 ")
    check(recorded == ListenerRegistration(id, "audible", "2026-11-29T08:01:00Z", 0, "另一部手机", "客厅"))
    check(registration(result = "not_audible", delay = "10").delayMs == null)
    check(registration().observedAt == null)
    check(registration(delay = "2147483647").delayMs == Int.MAX_VALUE)
    check(runCatching { registration(result = "") }.isFailure)
    check(runCatching { registration(delay = "-1") }.isFailure)
    check(runCatching { registration(delay = "2147483648") }.isFailure)
    check(runCatching { registration(date = "2026-02-29 16:01") }.isFailure)
    check(runCatching { registration(date = "+02026-11-29 16:01") }.isFailure)
    check(runCatching { registration(date = "2026-11-01 01:30", zone = "America/New_York") }.isFailure)
    check(runCatching { registration(date = "2026-03-08 02:30", zone = "America/New_York") }.isFailure)
    check(runCatching { registration(date = "0001-01-01 00:00", zone = "Asia/Shanghai") }.isFailure)
    check(registration(label = "📱".repeat(64)).deviceLabel?.length == 128)
    check(runCatching { registration(label = "📱".repeat(65)) }.isFailure)
    check(runCatching { registration(note = "a".repeat(241)) }.isFailure)
    check(runCatching { registration(note = "a\u0000b") }.isFailure)

    val scope = Any()
    val writes = ListenerRegistrationWrites<Any>()
    val attempt = checkNotNull(writes.begin(scope, "scene", recorded))
    check(writes.begin(scope, "scene", recorded) == null)
    writes.finish(attempt, confirmed = false)
    val retry = checkNotNull(writes.begin(scope, "scene", registration(
        date = "2026-11-29 16:01", delay = "0", label = "另一部手机", note = "客厅")))
    check(retry.key == attempt.key)
    writes.finish(attempt, confirmed = true)
    check(writes.begin(scope, "scene", recorded) == null)
    writes.finish(retry, confirmed = true)
    val newAttempt = checkNotNull(writes.begin(scope, "scene", recorded))
    check(newAttempt.key != retry.key)
    writes.finish(newAttempt, confirmed = false)
    val changed = checkNotNull(writes.begin(scope, "scene", recorded.copy(note = "另一次")))
    check(changed.key != newAttempt.key)
    writes.finish(changed, confirmed = false, conflict = true)
    val conflictRetry = checkNotNull(writes.begin(scope, "scene", recorded.copy(note = "另一次")))
    check(conflictRetry.key != changed.key)
    writes.finish(conflictRetry, confirmed = false)
    val changedScene = checkNotNull(writes.begin(scope, "other-scene", recorded))
    check(changedScene.key != newAttempt.key)
    val replacementScope = Any()
    val changedLogin = checkNotNull(writes.begin(replacementScope, "scene", recorded))
    check(changedLogin.key != newAttempt.key)
    writes.finish(changedScene, confirmed = false)
    check(writes.begin(replacementScope, "scene", recorded) == null)
    writes.clear()
    check(writes.begin(scope, "scene", recorded)?.key != newAttempt.key)

    check(listenerCheckWriteError(405, "") == listenerCheckWriteError(404, "http_error"))
    check(listenerCheckWriteError(404, "listener_task_not_found") != listenerCheckWriteError(404, ""))
    check(listenerCheckWriteError(null, "").contains("相同内容重试"))
    check(listenerCheckWriteError(503, "").contains("相同内容重试"))

    val response = mapOf("task_id" to id, "result" to "audible", "id" to id,
        "observed_at" to "2026-11-29T16:01:00+08:00", "recorded_at" to "2026-11-29T08:02:00Z")
    fun confirmed(values: Map<String, String> = response, delay: Any? = 0) =
        listenerRegistrationConfirmed(recorded, delay) { values[it].orEmpty() }
    check(confirmed())
    check(!confirmed(delay = null) && !confirmed(delay = "0"))
    check(!confirmed(response + ("observed_at" to "2026-11-29T08:00:00Z")))
    check(!confirmed(response + ("recorded_at" to "2026-11-29T08:00:00Z")))
    check(!confirmed(response + ("result" to "partial")))
    println("Listener checks passed.")
}
