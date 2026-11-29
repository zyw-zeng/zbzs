package cn.zbzs.liveassistant

internal data class PlaybackScene(val id: String, val generation: Long)

internal data class PlaybackSceneFrame(val scene: PlaybackScene?, val status: String) {
    val idle: Boolean get() = scene == null && status == "idle"
}

internal data class ApprovedScenePlayback(val scene: PlaybackScene, val confirmation: SceneActivationApproval,
                                          private val observed: Boolean = false) {
    fun allows(candidate: PlaybackScene, stopVersion: Int, connectionVersion: Long): Boolean =
        candidate == scene && confirmation.matches(stopVersion, connectionVersion)

    fun afterFrame(frame: PlaybackSceneFrame): ApprovedScenePlayback? {
        if (frame.idle) return if (observed) null else this
        val next = frame.scene ?: return this
        if (next.id != scene.id || next.generation < scene.generation) return this
        if (next.generation > scene.generation) return null
        return when (frame.status) {
            "paused", "stopping", "ended", "failed", "interrupted" -> null
            "starting", "active" -> if (observed) this else copy(observed = true)
            else -> this
        }
    }
}
