package cn.zbzs.liveassistant

import java.time.OffsetDateTime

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
        latestCheck = ListenerObservation("partial", time, 0), checkCount = 2)
    val narration = checkNotNull(listenerTaskText(heard, ::localTime))
    check("讲解" in narration.heading)
    check(narration.lines.any { it == "设备终态回执 · 暂无记录" })
    check(narration.lines.any { "听到部分语音" in it && "08:01" in it && "0 ms" in it })
    check(narration.lines.any { "2 次" in it })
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
    println("Listener checks passed.")
}
