package cn.zbzs.liveassistant

import java.time.Instant

internal data class SceneStatusPoll<Scope : Any, Scene : Any>(
    val scope: Scope,
    val scene: Scene,
    val visit: Long,
    val viewEpoch: Int,
) {
    fun matches(currentScope: Scope?, currentScene: Scene?, currentVisit: Long?, currentViewEpoch: Int): Boolean =
        scope === currentScope && scene === currentScene && visit == currentVisit && viewEpoch == currentViewEpoch
}

internal data class CurrentSceneStatus(
    val confirmedAt: Instant? = null,
    val requestedAt: Long? = null,
    val readFailed: Boolean = false,
) {
    fun awaitingRead() = copy(requestedAt = null, readFailed = false)

    fun failed() = copy(requestedAt = null, readFailed = true)

    fun isRecent(now: Long): Boolean =
        requestedAt != null && now - requestedAt in 0L..SCENE_SNAPSHOT_MAX_AGE_MS

    fun display(phaseLabel: String, now: Long, formatTime: (Instant) -> String): String {
        if (isRecent(now)) return phaseLabel
        val label = if (readFailed) "场次状态暂无法核对" else "正在核对场次状态"
        return confirmedAt?.let { "$label\n上次确认  $phaseLabel · ${formatTime(it)}" } ?: label
    }
}
