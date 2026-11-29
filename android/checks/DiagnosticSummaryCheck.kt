package cn.zbzs.liveassistant

fun main() {
    val scene = DiagnosticSummaryScene("423a7f73-7168-40c3-9d25-16d8240fc3c6", "douyinlive", "shadow", "ready", 3)
    val asOf = "2026-11-29T15:45:01.123456+08:00"
    val snapshot = mapOf("as_of" to asOf, "source_state" to "inactive", "device_state" to "missing",
        "last_comment_at" to "malformed-private-error", "comment_text" to "private-comment", "device_token" to "secret-token")
    val event = "c5d5f967-1556-4ac0-8b95-6c514f26330e"
    val task = "97abf84b-56a9-4dad-9d75-595bc315d813"
    val trace = mapOf("event_id" to event, "task_id" to task, "received_at" to asOf, "playing_at" to asOf,
        "nickname" to "private-nickname", "reason_code" to "raw-error")
    fun field(values: Map<String, String>): (String) -> String = { key -> values[key].orEmpty() }

    val full = checkNotNull(diagnosticSummaryText(scene, field(snapshot), field(trace)))
    check(full.contains("业务场次编号 ${scene.id}") && full.contains("抖音评论源") && full.contains("影子观察") && full.contains("待启动"))
    check(full.contains("事件 ID $event") && full.contains("任务 ID $task"))
    check(full.contains("2026-11-29T07:45:01.123456Z") && !full.contains("+08:00"))
    check(listOf("private-comment", "secret-token", "private-nickname", "raw-error", "malformed-private-error").none(full::contains))
    check(full.contains("设备起播回执") && !full.contains("本机起播回执"))
    check(!full.contains("设备完成回执"))
    check(diagnosticDeviceStateLabel("revoked") == "设备已停用")
    check(diagnosticDeviceStateLabel("unrecognized") == "设备状态未知")
    val revoked = checkNotNull(diagnosticSummaryText(scene, field(snapshot + ("device_state" to "revoked")), null))
    check(revoked.contains("设备已停用") && !revoked.contains("设备在线"))

    for (value in listOf("", "not-a-receipt-time")) {
        check(diagnosticTaskStateLabel("completed", value) == "已完成，完成回执待核对")
        val unknownReceipt = checkNotNull(diagnosticSummaryText(scene, field(snapshot), field(trace + ("completed_at" to value))))
        check(!unknownReceipt.contains("设备完成回执"))
    }
    check(diagnosticTaskStateLabel("completed", asOf) == "已完成")
    for ((status, label) in listOf("stopped" to "已停止", "failed" to "失败")) {
        check(diagnosticTaskStateLabel(status, asOf) == label)
        val priorReceipt = trace + mapOf("task_status" to status, "completed_at" to asOf)
        val copy = checkNotNull(diagnosticSummaryText(scene, field(snapshot), field(priorReceipt)))
        check(copy.contains("设备完成回执 2026-11-29T07:45:01.123456Z") && !copy.contains("本机完成回执"))
    }

    val empty = checkNotNull(diagnosticSummaryText(scene, field(snapshot), null))
    check(empty.contains("业务场次编号") && !empty.contains("事件 ID") && !empty.contains("任务 ID"))
    val invalid = checkNotNull(diagnosticSummaryText(scene, field(snapshot), field(trace + ("task_id" to "private-task"))))
    check(!invalid.contains("private-task") && !invalid.contains("任务 ID"))
    check(diagnosticSummaryText(scene, field(emptyMap()), null) == null)
    check(diagnosticSummaryText(scene.copy(id = "1-2-3-4-5"), field(snapshot), null) == null)
    check(diagnosticSummaryCurrent(scene, scene))
    check(!diagnosticSummaryCurrent(scene, scene.copy(generation = 4)))
    check(!diagnosticSummaryCurrent(scene, scene.copy(status = "paused")))
    check(!diagnosticSummaryCurrent(scene, null) && !diagnosticSummaryCurrent(null, scene))

    val waiting = checkNotNull(sceneStopEvidence("attended", "stopping", "", started = true))
    check(waiting.label == "等待设备停声确认或保护时间结束")
    check(sceneStopEvidence("attended", "stopping", "device_ack", started = true) == waiting)
    val acknowledged = checkNotNull(sceneStopEvidence("attended", "ended", "device_ack", started = true))
    check(acknowledged.label == "设备已确认停声")
    val serverEnded = checkNotNull(sceneStopEvidence("attended", "ended", "lease_expired", started = false))
    check(serverEnded.label == "服务端已结束，暂无设备停声确认")
    val unknown = checkNotNull(sceneStopEvidence("attended", "ended", "", started = true))
    check(unknown.label == "暂无设备停声确认记录")
    check(sceneStopEvidence("attended", "ended", "unrecognized", started = true) == unknown)
    check(sceneStopEvidence("attended", "ended", "", started = false) == null)
    check(sceneStopEvidence("shadow", "ended", "device_ack", started = true) == null)
    for (phase in listOf("ready", "paused", "active", "failed", "interrupted")) {
        check(sceneStopEvidence("attended", phase, "device_ack", started = true) == null)
    }
    val ending = scene.copy(mode = "attended", status = "stopping", stopEvidence = waiting)
    val endedWithAck = ending.copy(status = "ended", stopEvidence = acknowledged)
    val endedByServer = endedWithAck.copy(stopEvidence = serverEnded)
    check(!diagnosticSummaryCurrent(ending, endedWithAck))
    check(!diagnosticSummaryCurrent(endedWithAck, endedByServer))
    check(!diagnosticSummaryCurrent(endedWithAck, endedWithAck.copy(id = event)))
    check("停声确认 ${waiting.label}" in checkNotNull(diagnosticSummaryText(ending, field(snapshot), null)))
    check("停声确认 ${acknowledged.label}" in checkNotNull(diagnosticSummaryText(endedWithAck, field(snapshot), null)))
    check("停声确认 ${serverEnded.label}" in checkNotNull(diagnosticSummaryText(endedByServer, field(snapshot), null)))
    check("停声确认" !in diagnosticSummaryText(scene, field(snapshot + ("stop_confirmation" to "device_ack")), null).orEmpty())

    val seventh = "b15ddb6d-7070-4eac-ac5a-5b813432a203"
    val seventhTime = "2026-11-29T15:45:01.123001+08:00"
    val evidence = checkNotNull(diagnosticCommentEvidenceText(scene.id, seventh.uppercase(), seventhTime, "7611023047430929304"))
    check(evidence.lines() == listOf(
        "弹幕证据（时间为 UTC）", "业务场次编号 ${scene.id}", "抖音平台场次编号 7611023047430929304",
        "事件 ID $seventh", "后端收到评论 2026-11-29T07:45:01.123001Z",
    ))
    check(!evidence.contains(event) && !evidence.contains("+08:00"))
    val withoutPlatform = checkNotNull(diagnosticCommentEvidenceText(scene.id, seventh, seventhTime, "fixture-${scene.id}"))
    check(!withoutPlatform.contains("平台场次编号"))
    check(diagnosticCommentEvidenceText(scene.id, "1-2-3-4-5", seventhTime) == null)
    check(diagnosticCommentEvidenceText("1-2-3-4-5", seventh, seventhTime) == null)
    check(diagnosticCommentEvidenceText(scene.id, seventh, "2026-11-29T15:45:01") == null)

    val outcomes = mapOf(
        "received" to 11L, "played" to 2L, "pending" to 3L, "unplayed" to 1L,
        "protected" to 2L, "unmatched" to 1L, "handoff" to 1L, "ignored" to 1L,
    )
    val outcomeLines = checkNotNull(diagnosticCommentOutcomeLines("douyinlive", "douyinlive", outcomes::get))
    check(outcomeLines == listOf(
        "抖音评论源 · 收到 11 条",
        "已完成送音 2 · 处理中 3 · 任务未完成 1",
        "保护转人工 2 · 无可用答复 1 · 其他转人工 1 · 仅记录及其他 1",
        "已完成送音按设备完成回执统计。观众端听音请查看独立听音记录。",
    ))
    val zeros = outcomes.mapValues { 0L }
    check(diagnosticCommentOutcomeLines("fixture", "fixture", zeros::get)?.first() == "本地联调数据 · 收到 0 条")
    check(diagnosticCommentOutcomeLines("douyinlive", "fixture", outcomes::get) == null)
    check(diagnosticCommentOutcomeLines("fixture", "fixture") { null } == null)
    check(diagnosticCommentOutcomeLines("douyinlive", "douyinlive", (outcomes - "protected")::get) == null)
    check(diagnosticCommentOutcomeLines("douyinlive", "douyinlive", (outcomes + ("ignored" to -1L))::get) == null)
    check(diagnosticCommentOutcomeLines("douyinlive", "douyinlive", (outcomes + ("received" to 12L))::get) == null)
    val overflow = outcomes + ("received" to Long.MAX_VALUE) + ("played" to Long.MAX_VALUE)
    check(diagnosticCommentOutcomeLines("douyinlive", "douyinlive", overflow::get) == null)
    println("Diagnostic summary checks passed.")
}
