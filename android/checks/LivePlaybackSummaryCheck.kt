package cn.zbzs.liveassistant

import java.time.Instant

fun main() {
    val now = Instant.parse("2026-11-29T12:00:00Z")
    val playing = LivePlaybackSnapshot(now, true, 2, "reply", "playing", "playing", now.toString())
    fun status(snapshot: LivePlaybackSnapshot? = playing, mode: String = "attended", phase: String = "active",
               online: Boolean = true, armed: Boolean = true, age: Long? = 0L) =
        livePlaybackText(snapshot, mode, phase, online, armed, age)

    check(status() == LivePlaybackText("互动回复 · 设备已上报送音中", "待播 2 条", now))
    check(status(playing.copy(taskKind = "narration", taskStatus = "dispatched")).current == "空闲讲解 · 已下发给设备")
    check(status(playing.copy(taskStatus = "accepted")).current == "互动回复 · 设备已接单")
    check(status(playing.copy(taskStatus = "", pendingTasks = 0)) == LivePlaybackText("暂无播报", "待播 0 条", now))

    check(status(phase = "paused") == LivePlaybackText("场次已暂停"))
    check(status(phase = "ended") == LivePlaybackText("场次已结束"))
    check(status(mode = "shadow") == LivePlaybackText("影子观察不送音"))
    check(livePlaybackText(playing, "attended", "paused", true, true, 0L, sceneStatusCurrent = false) ==
        LivePlaybackText("播报状态暂不可确认"))
    check(livePlaybackText(playing, "shadow", "active", true, true, 0L, sceneStatusCurrent = false) ==
        LivePlaybackText("影子观察不送音"))
    check(status(online = false) == LivePlaybackText("设备通道未连接"))
    check(status(armed = false) == LivePlaybackText("本机未启用送音"))
    check(status(phase = "starting", armed = false).current == "开场确认中 · 本机未启用送音")
    check(status(phase = "starting", armed = true).current == "开场确认中")

    val approved = PlaybackScene("fixture-scene", 3)
    PlaybackStatus.sceneApproval = ApprovedScenePlayback(approved, PlaybackStatus.captureApproval(attended = true))
    try {
        check(PlaybackStatus.armed)
        val matching = PlaybackStatus.allowsPlayback(approved)
        check(status(armed = matching) == status())
        check(status(phase = "starting", armed = matching).current == "开场确认中")
        check(localPlaybackRecovery("attended", "active", matching) == null)
        for (other in listOf(approved.copy(generation = 4), approved.copy(id = "different-scene"))) {
            val locallyArmed = PlaybackStatus.allowsPlayback(other)
            check(status(armed = locallyArmed) == LivePlaybackText("本机未启用送音"))
            check(localPlaybackRecovery("attended", "active", locallyArmed)?.contains("暂停助播") == true)
        }
        check(status(phase = "", armed = false) == LivePlaybackText("尚未创建场次"))
        check(status(mode = "shadow", armed = false) == LivePlaybackText("影子观察不送音"))
    } finally {
        PlaybackStatus.sceneApproval = null
    }

    val earlierSnapshot = now.minusSeconds(60)
    check(status(playing.copy(asOf = earlierSnapshot), age = 5_000L) == status().copy(asOf = earlierSnapshot))
    for (unavailable in listOf(status(age = null), status(age = -1L), status(age = 5_001L), status(snapshot = null),
        status(playing.copy(available = false)))) {
        check(unavailable == LivePlaybackText("播报状态暂不可确认"))
    }
    check(deviceReceiptLabel("playing") == "已开始送音")
    check(deviceReceiptLabel("completed") == "已完成送音")

    println("Live playback summary checks passed")
}
