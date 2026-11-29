package cn.zbzs.liveassistant

fun main() {
    check(sceneUsesLocalDevice("local", "local"))
    check(!sceneUsesLocalDevice("local", "other"))
    check(!sceneUsesLocalDevice("", ""))
    check(!sceneUsesLocalDevice("local", ""))

    val login = Any()
    val original = SceneActivationApproval(stopVersion = 2, connectionVersion = 9)
    val visit = DeviceTransferVisit(login, "local", 4, 7, original)
    check(visit.matches(login, "local", 4, 7, original))
    check(!visit.matches(Any(), "local", 4, 7, original))
    check(!visit.matches(null, "local", 4, 7, original))
    check(!visit.matches(login, "other", 4, 7, original))
    check(!visit.matches(login, "local", null, 7, original))
    check(!visit.matches(login, "local", 5, 7, original))
    check(!visit.matches(login, "local", 4, 8, original))
    check(!visit.matches(login, "local", 4, 7, original.copy(stopVersion = 3)))
    check(!visit.matches(login, "local", 4, 7, original.copy(connectionVersion = 10)))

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
