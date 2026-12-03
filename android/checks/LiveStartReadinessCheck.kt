package cn.zbzs.liveassistant

import java.time.Instant
import java.util.TimeZone

fun main() {
    val target = LiveStartTarget("room/one", "attended", true)
    check(target.path("id/device") ==
        "app/rooms/room%2Fone/start-readiness?mode=attended&narration_enabled=true&device_id=id%2Fdevice")
    check(target.copy(mode = "shadow", narrationEnabled = false).path("") ==
        "app/rooms/room%2Fone/start-readiness?mode=shadow&narration_enabled=false")
    check(target.path("id/device", plannedMinutes = 60) ==
        "app/rooms/room%2Fone/start-readiness?mode=attended&narration_enabled=true&device_id=id%2Fdevice&planned_minutes=60")
    check(target.copy(sessionId = "session/ready").path("id/device", plannedMinutes = 60) ==
        "app/rooms/room%2Fone/start-readiness?mode=attended&narration_enabled=true&device_id=id%2Fdevice&session_id=session%2Fready&planned_minutes=60")
    check(target.copy(sessionId = "session/paused").path("") == target.path(""))
    check(liveStartPlannedMinutes(" 60 ") == 60)
    check(target.path("", liveStartPlannedMinutes(" 0060 ")).endsWith("&planned_minutes=60"))
    check(liveStartPlannedMinutes("2147483647") == Int.MAX_VALUE)
    check(listOf("", "0", "-1", "1.5", "2147483648").all { liveStartPlannedMinutes(it) == null })
    val checks = mapOf(
        "room_authorization" to "valid", "source" to "configured", "timestamp" to "missing",
        "worker" to "offline", "tts" to "not_configured", "voice" to "missing",
        "device" to "unregistered", "narration" to "missing",
    )
    val lines = checkNotNull(liveStartReadinessLines(checks::get))
    check(lines.any { "助播开场时核对抖音场次" in it })
    check(lines.any { "影子观察" in it })
    check(lines.any { "设备页" in it })
    check(liveStartReadinessLines((checks - "timestamp")::get) == null)
    check(liveStartReadinessLines((checks + ("source" to "unknown"))::get) == null)
    val fixture = checks + mapOf("source" to "fixture", "timestamp" to "not_required", "worker" to "not_required",
        "tts" to "not_required", "voice" to "not_required", "device" to "not_required", "narration" to "not_requested")
    val fixtureLines = checkNotNull(liveStartReadinessLines(fixture::get))
    check(fixtureLines.size == 2 && fixtureLines.any { "本地联调" in it })
    val attendedFixture = fixture + mapOf("voice" to "ready", "device" to "usb_ready", "narration" to "ready")
    val attendedFixtureLines = checkNotNull(liveStartReadinessLines(attendedFixture::get))
    check(attendedFixtureLines.any { "已发布讲解话术" in it })
    check(attendedFixtureLines.any { "默认音色" in it })
    check(attendedFixtureLines.any { "USB 就绪上报" in it })
    check(liveStartDeviceProblem(attended = false, connected = false, usbVerified = false) == null)
    check(liveStartDeviceProblem(attended = true, connected = true, usbVerified = true) == null)
    check(liveStartDeviceProblem(attended = true, connected = false, usbVerified = true)?.contains("设备通道") == true)
    check(liveStartDeviceProblem(attended = true, connected = true, usbVerified = false)?.contains("USB") == true)
    check(liveStartDeviceProblem(attended = true, connected = false, usbVerified = false)?.contains("USB") == true)
    val login = Any()
    val choice = login to "room-b"
    check(selectedLiveRoomId(listOf("room-a", "room-b"), "room-a", login, choice) == "room-b")
    check(selectedLiveRoomId(listOf("room-b", "room-a"), "room-a", login, choice) == "room-b")
    check(selectedLiveRoomId(listOf("room-a", "room-c"), "room-c", login, choice) == "room-c")
    check(selectedLiveRoomId(listOf("room-a", "room-c"), "room-b", login, choice) == "room-a")
    check(selectedLiveRoomId(listOf("room-a", "room-b"), "room-a", Any(), choice) == "room-a")
    check(selectedLiveRoomId(emptyList(), "room-a", login, choice).isEmpty())

    val authorized = listOf("room-a", "room-b")
    val prepared = login to "room-a"
    fun next(default: String, temporary: Pair<Any, String>?) = selectedLiveRoomId(authorized, default, login, temporary)
    // Confirming an untouched default does not pin it across future configuration reads.
    check(next("room-b", consumeLiveRoomChoice(null, null, login, "room-a")) == "room-b")
    // Leaving the preparation view or losing the create response must keep the explicit selection.
    check(next("room-b", prepared) == "room-a")
    val outcomeUnknown = consumeLiveRoomChoice(prepared, prepared, login, null)
    check(outcomeUnknown === prepared && next("room-b", outcomeUnknown) == "room-a")
    // Retrying the same creation reconciles the ready scene with the selection it consumes.
    val reconciled = consumeLiveRoomChoice(outcomeUnknown, prepared, login, "room-a")
    check(reconciled == null && next("room-b", reconciled) == "room-b")
    check(consumeLiveRoomChoice(prepared, prepared, login, "room-b") === prepared)
    val laterChoice = login to "room-a"
    check(consumeLiveRoomChoice(laterChoice, prepared, login, "room-a") === laterChoice)
    val freshLogin = Any()
    val newUserChoice = freshLogin to "room-b"
    check(consumeLiveRoomChoice(newUserChoice, prepared, login, "room-a") === newUserChoice)
    check(selectedLiveRoomId(authorized, "room-b", freshLogin, prepared) == "room-b")

    val stamp = "2026-11-27T15:59:59.999+00:00"
    val asOf = checkNotNull(currentStartReadinessTime(target, target.roomId, "attended", stamp, null))
    check(asOf == Instant.parse("2026-11-27T15:59:59.999Z"))
    check(currentStartReadinessTime(target, "different", "attended", stamp, null) == null)
    check(currentStartReadinessTime(target, target.roomId, "shadow", stamp, null) == null)
    check(currentStartReadinessTime(target, target.roomId, "attended", "invalid", null) == null)
    check(currentStartReadinessTime(target, target.roomId, "attended", "2026-11-27T15:59:59.999", null) == null)
    check(currentStartReadinessTime(target, target.roomId, "attended", stamp, asOf.plusSeconds(1)) == null)
    check(currentStartReadinessTime(target, target.roomId, "attended", stamp, asOf) == asOf)
    val plan = mapOf("starts_at" to "2026-11-27T15:59:59.999Z", "ends_at" to "2026-11-27T16:59:59.999+00:00",
        "coverage" to "covered")
    val planText = checkNotNull(startReadinessPlanText(asOf, 60, 60, plan::get))
    check("授权覆盖计划时长" in planText && "2026-11-27 23:59:59.999" in planText &&
        "2026-11-28 00:59:59.999" in planText && "北京时间" in planText)
    check(startReadinessPlanText(asOf, 60, 60L, plan::get) == planText)
    check(startReadinessPlanText(asOf, 60, "60", plan::get) == null)
    check(startReadinessPlanText(asOf, 60, 60.0, plan::get) == null)
    check(startReadinessPlanText(asOf, 60, 60, (plan + ("coverage" to "expires_by_plan_end"))::get)
        ?.contains("计划结束时或之前到期") == true)
    check(startReadinessPlanText(asOf, 60, 60, (plan + ("coverage" to "unavailable"))::get)
        ?.contains("暂无法确认") == true)
    check(startReadinessPlanText(asOf, 60, 45, plan::get) == null)
    check(startReadinessPlanText(asOf, 60, null, plan::get) == null)
    check(startReadinessPlanText(asOf, 60, 60, (plan + ("ends_at" to stamp))::get) == null)
    check(startReadinessPlanText(asOf.plusSeconds(1), 60, 60, plan::get) == null)
    check(startReadinessPlanText(asOf, 60, 60, (plan - "coverage")::get) == null)

    val cutoff = "2026-11-27T16:00:00+00:00"
    val later = "2026-11-28T16:00:00Z"
    val byRoom = mapOf("account_valid_until" to later, "room_valid_until" to cutoff,
        "effective_valid_until" to cutoff, "limiting_factor" to "room")
    val defaultZone = TimeZone.getDefault()
    try {
        TimeZone.setDefault(TimeZone.getTimeZone("America/Los_Angeles"))
        check(startReadinessPlanText(asOf, 60, 60, plan::get) == planText)
        val roomWindow = checkNotNull(startAuthorizationWindowText(asOf, byRoom::get))
        check("2026-11-28 00:00:00（北京时间）" in roomWindow && "房间授权" in roomWindow)
    } finally {
        TimeZone.setDefault(defaultZone)
    }
    val byAccount = byRoom - "room_valid_until" + mapOf("limiting_factor" to "account", "account_valid_until" to cutoff)
    check(startAuthorizationWindowText(asOf, byAccount::get)?.contains("账号资格") == true)
    val both = byRoom + mapOf("limiting_factor" to "both", "account_valid_until" to cutoff)
    check(startAuthorizationWindowText(asOf, both::get)?.contains("同一时刻") == true)
    check(startAuthorizationWindowText(Instant.parse("2026-11-27T16:00:00Z"), byRoom::get) == null)
    check(startAuthorizationWindowText(asOf, (byRoom + ("limiting_factor" to "account"))::get) == null)
    check(startAuthorizationWindowText(asOf, (byRoom + ("effective_valid_until" to later))::get) == null)
    check(startAuthorizationWindowText(asOf, (byRoom + ("effective_valid_until" to cutoff.removeSuffix("+00:00")))::get) == null)
    check(startAuthorizationWindowText(asOf) { null } == null)

    check(liveStartAuthorizationProblem("missing", true)?.contains("刷新") == true)
    check(liveStartAuthorizationProblem("missing", false)?.contains("管理员") == true)
    check(liveStartAuthorizationProblem("playback_forbidden", true)?.contains("影子观察") == true)
    val readyProblem = checkNotNull(liveStartAuthorizationProblem("playback_forbidden", true, readyDraft = true))
    val denied = checks + ("room_authorization" to "playback_forbidden")
    check(liveStartReadinessLines(denied::get, readyProblem)?.first()?.contains("结束待启动") == true)
    check(liveStartAuthorizationProblem("playback_forbidden", true, resuming = true)?.contains("恢复") == true)
    check(liveStartAuthorizationProblem("playback_forbidden", false) == null)
    check(liveStartAuthorizationProblem(null, true) == null)
    check(liveStartAuthorizationProblem("valid", true) == null)

    check(liveStartOccupancyProblem(null) == null)
    check(liveStartOccupancyProblem("not_checked") == null)
    val roomBusy = checkNotNull(liveStartOccupancyProblem("room_busy"))
    val deviceBusy = checkNotNull(liveStartOccupancyProblem("device_busy"))
    check("原场控设备" in roomBusy && "等候停声" in roomBusy && "刷新" in roomBusy)
    check("这台设备" in deviceBusy && "结束" in deviceBusy && "刷新" in deviceBusy)
    check(liveStartOccupancyProblem(null, roomBusy) == roomBusy) // Transport failure and older servers do not clear a known conflict.
    check(liveStartOccupancyProblem("not_checked", roomBusy) == roomBusy)
    check(liveStartOccupancyProblem("unrecognized", roomBusy) == roomBusy)
    check(liveStartOccupancyProblem("device_busy", roomBusy) == deviceBusy)
    check(liveStartOccupancyProblem("available", deviceBusy) == null)
    check(liveStartReadinessLines((checks + ("occupancy" to "room_busy"))::get)?.contains("场次占用 · $roomBusy") == true)
    check(liveStartReadinessLines((checks + ("occupancy" to "available"))::get)?.any { "暂无冲突" in it } == true)
    check(liveStartReadinessLines((checks + ("occupancy" to "not_checked"))::get)?.any { "未核对" in it } == true)
    check(liveStartReadinessLines((checks + ("occupancy" to "unrecognized"))::get) == lines)
    println("Live start readiness checks passed.")
}
