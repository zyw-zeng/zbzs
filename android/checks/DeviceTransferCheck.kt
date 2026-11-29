package cn.zbzs.liveassistant

fun main() {
    check(sceneUsesLocalDevice("local", "local"))
    check(!sceneUsesLocalDevice("local", "other"))
    check(!sceneUsesLocalDevice("", ""))
    check(!sceneUsesLocalDevice("local", ""))

    val ready = "2026-11-29T12:00:06+00:00"
    check(!deviceTransferWaiting("", "")) { "Ordinary paused scenes do not have a transfer deadline" }
    check(deviceTransferWaiting(ready, "")) { "A transfer response alone cannot confirm the deadline passed" }
    check(deviceTransferWaiting(ready, "2026-11-29T12:00:05.999999Z"))
    check(!deviceTransferWaiting(ready, "2026-11-29T20:00:06+08:00"))
    check(!deviceTransferWaiting(ready, "2026-11-29T12:00:07Z"))
    check(deviceTransferWaiting(ready, "malformed"))
    check(deviceTransferWaiting("malformed", "2026-11-29T12:00:07Z"))

    println("Device transfer checks passed")
}
