package cn.zbzs.liveassistant

fun main() {
    val idle = playbackCancellation("active", 7, null, null, null, "idle")
    check(idle.revoke && !idle.acknowledgeStop) { "The idle cancellation must revoke the current lease immediately" }

    val wrongSession = playbackCancellation("active", 7, "other", 8, null, "stopping")
    check(!wrongSession.revoke && !wrongSession.acknowledgeStop) { "An unrelated scene must not revoke or acknowledge the active scene" }

    val stale = playbackCancellation("active", 7, "active", 6, null, "stopping")
    check(!stale.revoke && !stale.acknowledgeStop) { "An earlier generation must not affect the current scene" }

    val stopping = playbackCancellation("active", 7, "active", 8, null, "stopping")
    check(stopping.revoke && stopping.acknowledgeStop) { "A matching stop must revoke the lease and confirm the new generation" }

    val alreadyStopped = playbackCancellation(null, null, "active", 8, null, "stopping")
    check(!alreadyStopped.revoke && alreadyStopped.acknowledgeStop) { "An already stopped device can still confirm the scene stop" }

    val inconsistent = playbackCancellation("active", 7, null, null, "unexpected-lease", "idle")
    check(!inconsistent.revoke && !inconsistent.acknowledgeStop) { "An idle cancellation must carry no lease" }

    val target = PlaybackScene("active", 8)
    val stopFrame = PlaybackSceneFrame(target, "stopping")
    val previous = PlaybackScene("active", 7)
    val pausedFrame = PlaybackSceneFrame(previous, "paused")
    fun stopScene(frame: PlaybackSceneFrame = stopFrame, known: PlaybackSceneFrame? = pausedFrame,
                  local: PlaybackScene? = null, approval: PlaybackScene? = null,
                  noLease: Boolean = true, remaining: Any? = 0) =
        playbackStopScene(frame, known, local, approval, noLease, remaining)

    check(stopScene() == target)
    check(stopScene(known = null) == target)
    check(stopScene(known = null, local = previous, approval = previous) == target)
    check(stopScene(frame = PlaybackSceneFrame(previous, "stopping")) == previous)
    check(stopScene(frame = PlaybackSceneFrame(previous.copy(generation = 6), "stopping")) == null)
    check(stopScene(known = PlaybackSceneFrame(target, "ended")) == null)
    check(stopScene(known = PlaybackSceneFrame(PlaybackScene("finished-other", 9), "ended")) == target)
    check(stopScene(known = PlaybackSceneFrame(PlaybackScene("other", 6), "paused")) == null)
    check(stopScene(known = null, local = PlaybackScene("other", 6)) == null)
    check(stopScene(known = null, approval = target.copy(generation = 9)) == null)
    check(stopScene(known = null, approval = target.copy(id = "other")) == null)
    check(stopScene(frame = stopFrame.copy(status = "paused")) == null)
    check(stopScene(frame = stopFrame.copy(scene = null)) == null)
    check(stopScene(frame = stopFrame.copy(scene = target.copy(generation = -1))) == null)
    check(stopScene(noLease = false) == null && stopScene(remaining = 100) == null && stopScene(remaining = -1) == null)
    check(stopScene(remaining = null) == null && stopScene(remaining = 0.5) == null && stopScene(remaining = "0") == null)
    check(stopScene(remaining = 0L) == target)

    val acks = PlaybackStopAcknowledgements()
    val order = mutableListOf<String>()
    fun acknowledge(scene: PlaybackScene, queued: Boolean = true) =
        acks.acknowledge(scene, stop = { order += "stop" }, send = {
            order += "ack:${it.generation}"
            queued
        })
    acknowledge(target)
    check(order == listOf("stop", "ack:8"))
    acknowledge(target)
    check(order.count { it == "ack:8" } == 1)
    acknowledge(target.copy(generation = 9))
    check(order.takeLast(2) == listOf("stop", "ack:9"))
    val notQueued = target.copy(generation = 10)
    acknowledge(notQueued, queued = false)
    check(order.takeLast(2) == listOf("stop", "ack:10"))
    acknowledge(notQueued)
    check(order.takeLast(2) == listOf("stop", "ack:10"))
    acknowledge(notQueued)
    check(order.count { it == "ack:10" } == 2)
    acks.reset()
    acknowledge(target)
    check(order.takeLast(2) == listOf("stop", "ack:8"))

    println("Playback cancellation checks passed")
}
