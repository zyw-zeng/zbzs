package cn.zbzs.liveassistant

fun main() {
    val scene = PlaybackScene("approved-scene", 7)
    val pending = ApprovedScenePlayback(scene, SceneActivationApproval(3, 16))
    check(pending.allows(scene, 3, 16))
    check(!pending.allows(PlaybackScene("other-scene", 7), 3, 16))
    check(!pending.allows(scene.copy(generation = 6), 3, 16))
    check(!pending.allows(scene.copy(generation = 8), 3, 16))
    check(!pending.allows(scene, 4, 16))
    check(!pending.allows(scene, 3, 17))

    val idle = PlaybackSceneFrame(null, "idle")
    check(pending.afterFrame(idle) == pending)
    check(pending.afterFrame(PlaybackSceneFrame(PlaybackScene("unrelated", 10), "stopping")) == pending)
    check(pending.afterFrame(PlaybackSceneFrame(scene.copy(generation = 6), "paused")) == pending)
    check(pending.afterFrame(PlaybackSceneFrame(scene.copy(generation = 8), "starting")) == null)
    check(pending.afterFrame(PlaybackSceneFrame(scene.copy(generation = 8), "active")) == null)

    for (status in listOf("paused", "stopping", "ended", "failed", "interrupted")) {
        check(pending.afterFrame(PlaybackSceneFrame(scene, status)) == null)
        check(pending.afterFrame(PlaybackSceneFrame(scene.copy(generation = 8), status)) == null)
    }
    val observedStarting = checkNotNull(pending.afterFrame(PlaybackSceneFrame(scene, "starting")))
    check(observedStarting.allows(scene, 3, 16))
    check(observedStarting.afterFrame(idle) == null)
    val observedActive = checkNotNull(pending.afterFrame(PlaybackSceneFrame(scene, "active")))
    check(observedActive.allows(scene, 3, 16))
    check(observedActive.afterFrame(idle) == null)
    println("Playback scene approval checks passed.")
}
