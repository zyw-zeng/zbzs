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

    println("Playback cancellation checks passed")
}
