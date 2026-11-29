package cn.zbzs.liveassistant

import java.net.URI

fun main() {
    val release = ServiceOriginPolicy("https://live.example", debug = false)
    val origin = "https://LIVE.example:443/"
    val id = "a931ada2-2794-4df5-bb7c-8e20105e7551"
    check(release.merchantReportUrl(origin) == "https://live.example/#/merchant/reports")
    val detail = URI(checkNotNull(release.merchantReportUrl(origin, id.uppercase())))
    check(detail.scheme == "https" && detail.host == "live.example" && detail.rawPath == "/")
    check(detail.rawQuery == null && detail.rawUserInfo == null)
    check(detail.rawFragment == "/merchant/reports?session_id=$id")
    val task = "8a722187-1099-4e86-820b-76ccd7739f11"
    val specific = URI(checkNotNull(release.merchantReportUrl(origin, id.uppercase(), task.uppercase())))
    check(specific.rawQuery == null && specific.rawUserInfo == null)
    check(specific.rawFragment == "/merchant/reports?session_id=$id&task_id=$task")
    check(release.merchantReportUrl(origin, taskId = task) == "https://live.example/#/merchant/reports")
    for (invalidTask in listOf("", "1-1-1-1-1", " $task", "$task&token=bad", "$task#/login")) {
        check(release.merchantReportUrl(origin, id, invalidTask) == detail.toString())
    }
    check(release.merchantReportUrl(origin, "not-a-scene", task) == null)

    val scene = DiagnosticSummaryScene(id, "douyinlive", "attended", "active", 5)
    val dispatch = mapOf("task_id" to task.uppercase(), "dispatched_at" to "2026-11-29T03:30:02Z")
    check(diagnosticReportTaskId(scene, scene, dispatch::get) == task)
    val receipt = mapOf("task_id" to task, "playing_at" to "2026-11-29T03:30:02+00:00")
    check(diagnosticReportTaskId(scene, scene, receipt::get) == task)
    check(diagnosticReportTaskId(null, scene, dispatch::get) == null)
    check(diagnosticReportTaskId(scene, scene.copy(generation = 6), dispatch::get) == null)
    val shadow = scene.copy(mode = "shadow")
    check(diagnosticReportTaskId(shadow, shadow, dispatch::get) == null)
    check(diagnosticReportTaskId(scene, scene, null) == null)
    check(diagnosticReportTaskId(scene, scene, mapOf("task_id" to task, "task_status" to "completed")::get) == null)
    check(diagnosticReportTaskId(scene, scene, (dispatch + ("task_id" to "$task&token=bad"))::get) == null)

    for (invalid in listOf("", "1-1-1-1-1", " $id", "$id&token=bad", "$id#/admin")) {
        check(release.merchantReportUrl(origin, invalid) == null)
    }
    for (invalid in listOf("https://other.example", "https://name@live.example", "https://live.example?token=bad")) {
        check(release.merchantReportUrl(invalid, id) == null)
    }
    val debug = ServiceOriginPolicy("", debug = true)
    check(debug.merchantReportUrl("http://127.0.0.1:8010/", id) ==
        "http://127.0.0.1:8010/#/merchant/reports?session_id=$id")
    check(debug.merchantReportUrl("http://public.example") == null)
    println("Merchant report link checks passed.")
}
