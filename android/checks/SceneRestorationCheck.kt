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
    check(active.occupiesDevice("local") && !active.occupiesDevice("other"))
    check(!ready.occupiesDevice("local") && !ended.occupiesDevice("local"))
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

    val login = Any()
    val faq = SharedContentRead<Any>()
    val voices = SharedContentRead<Any>()
    val faqLoad = checkNotNull(faq.begin(login, 1))
    val voiceLoad = checkNotNull(voices.begin(login, 1))
    check(faq.state == SharedContentReadState.LOADING && voices.state == SharedContentReadState.LOADING)
    check(faq.begin(login, 1) == null)
    check(restore(active, ended) == active)
    check(faq.finish(faqLoad, login, 1, success = false))
    check(faq.state == SharedContentReadState.UNAVAILABLE && voices.state == SharedContentReadState.LOADING)
    check(restore(vacant, ended) == ended)
    check(voices.finish(voiceLoad, login, 1, success = true))
    check(voices.state == SharedContentReadState.CURRENT)
    val retry = checkNotNull(voices.begin(login, 1))
    check(voices.hasSnapshot && voices.state == SharedContentReadState.LOADING)
    check(voices.finish(retry, login, 1, success = false))
    check(voices.hasSnapshot && voices.state == SharedContentReadState.STALE)

    val beforeVoiceConflict = checkNotNull(voices.begin(login, 1))
    voices.markStale()
    check(voices.hasSnapshot && voices.state == SharedContentReadState.STALE)
    check(!voices.finish(beforeVoiceConflict, login, 1, success = true))
    val afterVoiceConflict = checkNotNull(voices.begin(login, 1))
    check(!voices.finish(beforeVoiceConflict, login, 1, success = true))
    check(voices.finish(afterVoiceConflict, login, 1, success = true))
    check(voices.state == SharedContentReadState.CURRENT)

    val olderFaq = checkNotNull(faq.begin(login, 1))
    check(faq.canSend(olderFaq, login, 1))
    check(!faq.canSend(olderFaq, login, 2) && !faq.canSend(olderFaq, Any(), 1))
    faq.discardPending()
    check(!faq.finish(olderFaq, login, 1, success = true))
    val latestFaq = checkNotNull(faq.begin(login, 2))
    check(!faq.finish(olderFaq, login, 2, success = true))
    check(!faq.finish(latestFaq, login, 3, success = true))
    check(faq.finish(latestFaq, login, 2, success = true))
    val preMutation = checkNotNull(faq.begin(login, 2))
    faq.recordSnapshot()
    check(!faq.canSend(preMutation, login, 2) && !faq.finish(preMutation, login, 2, success = false))
    check(faq.state == SharedContentReadState.CURRENT)
    val beforeLogout = checkNotNull(faq.begin(login, 2))
    faq.reset()
    check(!faq.finish(beforeLogout, login, 2, success = true))
    check(faq.state == SharedContentReadState.NOT_LOADED && !faq.hasSnapshot)
    println("Scene restoration checks passed.")
}
