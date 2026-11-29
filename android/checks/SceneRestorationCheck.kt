package cn.zbzs.liveassistant

fun main() {
    val ended = LocalSceneIdentity("last", "local", "douyinlive", "ended")
    val active = LocalSceneIdentity("current", "local", "douyinlive", "active")
    val vacant = LocalSceneIdentity("", "", "", "")
    val ready = ended.copy(status = "ready", source = "fixture")
    var fallbackReads = 0
    fun restore(current: LocalSceneIdentity, remembered: LocalSceneIdentity?, previousId: String = "last") =
        chooseRestoredScene("local", current, previousId, { it }) { id ->
            check(id == previousId)
            fallbackReads++
            remembered
        }

    check(restore(active, ended) == active && fallbackReads == 0)
    check(restore(vacant, ended) == ended && fallbackReads == 1)
    check(restore(active.copy(deviceId = "other"), ended) == ended)
    check(restore(vacant, ready) == ready)
    check(restore(vacant, ended.copy(deviceId = "other")) == null)
    check(restore(vacant, ended.copy(source = "unknown")) == null)
    check(restore(vacant, ended.copy(id = "different")) == null)
    check(restore(vacant, null) == null)
    val reads = fallbackReads
    check(restore(vacant, ended, previousId = "") == null && fallbackReads == reads)
    for (status in terminalSceneStates) {
        val history = ended.copy(status = status)
        check(history.rememberedId("local") == "last")
        check(!history.maySendControls())
    }
    check(!ended.copy(status = "unknown").maySendControls())
    check(ready.maySendControls() && active.maySendControls())
    println("Scene restoration checks passed.")
}
