package cn.zbzs.liveassistant

fun main() {
    check(sceneRecoveryGuidance("active", "source_lease_expired") == null)
    check(sceneRecoveryGuidance("ready", "user_paused") == null)
    val source = checkNotNull(sceneRecoveryGuidance("paused", "source_lease_expired"))
    check("评论源租约" in source.reason && "抖音" in source.check)
    val usb = checkNotNull(sceneRecoveryGuidance("paused", "usb_unavailable"))
    check("USB" in usb.reason && "设备页" in usb.check)
    val transfer = checkNotNull(sceneRecoveryGuidance("paused", "device_transferred"))
    check("本机" in transfer.reason && "保护期" in transfer.check)
    val ended = checkNotNull(sceneRecoveryGuidance("ended", "user_stopped"))
    check("发起结束助播" in ended.reason && "新的助播场次" in ended.check)
    check(sceneRecoveryGuidance("stopping", "user_stopped") == ended)
    check(sceneRecoveryGuidance("paused", "product_fact_changed")?.check?.contains("「商品事实」") == true)
    check(sceneRecoveryGuidance("paused", "narration_changed")?.check?.contains("「空闲讲解稿」") == true)
    val unknown = checkNotNull(sceneRecoveryGuidance("paused", "private_unknown_code"))
    check("private_unknown_code" !in unknown.reason && "开播检查" in unknown.check)
    check(sceneRecoveryGuidance("interrupted", "")?.check?.contains("场次诊断") == true)

    check(sceneStartCheckAllowed("ready", SceneCheckControl.START, transferWaiting = false))
    check(!sceneStartCheckAllowed("paused", SceneCheckControl.START, transferWaiting = false))
    check(sceneStartCheckAllowed("paused", SceneCheckControl.RESUME, transferWaiting = false))
    check(!sceneStartCheckAllowed("paused", SceneCheckControl.RESUME, transferWaiting = true))
    check(sceneStartCheckAllowed("paused", null, transferWaiting = true))
    check(!sceneStartCheckAllowed("ended", SceneCheckControl.RESUME, transferWaiting = false))
    check(!sceneStartCheckAllowed("starting", null, transferWaiting = false))
    println("Scene recovery checks passed.")
}
