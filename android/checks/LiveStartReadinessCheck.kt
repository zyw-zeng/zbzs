package cn.zbzs.liveassistant

fun main() {
    val target = LiveStartTarget("room/one", "attended", true)
    check(target.path("id/device") ==
        "app/rooms/room%2Fone/start-readiness?mode=attended&narration_enabled=true&device_id=id%2Fdevice")
    check(target.copy(mode = "shadow", narrationEnabled = false).path("") ==
        "app/rooms/room%2Fone/start-readiness?mode=shadow&narration_enabled=false")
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
    check(attendedFixtureLines.any { "已发布讲解稿" in it })
    check(attendedFixtureLines.any { "默认音色" in it })
    check(attendedFixtureLines.any { "USB 就绪上报" in it })
    check(liveStartDeviceProblem(attended = false, connected = false, usbVerified = false) == null)
    check(liveStartDeviceProblem(attended = true, connected = true, usbVerified = true) == null)
    check(liveStartDeviceProblem(attended = true, connected = false, usbVerified = true)?.contains("设备通道") == true)
    check(liveStartDeviceProblem(attended = true, connected = true, usbVerified = false)?.contains("USB") == true)
    val login = Any()
    val choice = login to "room-b"
    check(selectedLiveRoomId(listOf("room-a", "room-b"), "room-a", login, choice) == "room-b")
    check(selectedLiveRoomId(listOf("room-b", "room-a"), "room-a", login, choice) == "room-b")
    check(selectedLiveRoomId(listOf("room-a", "room-c"), "room-c", login, choice) == "room-c")
    check(selectedLiveRoomId(listOf("room-a", "room-c"), "room-b", login, choice) == "room-a")
    check(selectedLiveRoomId(listOf("room-a", "room-b"), "room-a", Any(), choice) == "room-a")
    check(selectedLiveRoomId(emptyList(), "room-a", login, choice).isEmpty())
    println("Live start readiness checks passed.")
}
