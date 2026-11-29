package cn.zbzs.liveassistant

private data class TestLogin(val account: String)

fun main() {
    val launches = DeviceServiceStartup<TestLogin>()
    val originalLogin = TestLogin("merchant")
    val replacementLogin = TestLogin("merchant")

    check(!launches.hasPending())
    val stopped = launches.request(originalLogin, "device-A", 2)
    check(launches.hasPending())
    check(launches.take(stopped.ticket, originalLogin, 3) == null)
    check(!launches.hasPending())

    val signedOut = launches.request(originalLogin, "device-A", 3)
    check(launches.take(signedOut.ticket, null, 3) == null)

    val staleLogin = launches.request(originalLogin, "device-A", 3)
    check(launches.take(staleLogin.ticket, replacementLogin, 3) == null)

    val first = launches.request(replacementLogin, "device-B", 3)
    val newest = launches.request(replacementLogin, "device-C", 3)
    check(launches.take(first.ticket, replacementLogin, 3) == null)
    launches.discard(first.ticket)
    check(launches.take(null, replacementLogin, 3) == null)
    check(launches.take(newest.ticket, replacementLogin, 3) === newest)
    check(newest.deviceId == "device-C" && newest.scope === replacementLogin)
    check(launches.take(newest.ticket, replacementLogin, 3) == null)

    val rejectedByAndroid = launches.request(replacementLogin, "device-C", 3)
    launches.discard(rejectedByAndroid.ticket)
    check(launches.take(rejectedByAndroid.ticket, replacementLogin, 3) == null)

    val cancelled = launches.request(replacementLogin, "device-C", 3)
    launches.cancel()
    check(!launches.hasPending())
    val manualRetry = launches.request(replacementLogin, "device-C", 4)
    check(launches.take(cancelled.ticket, replacementLogin, 4) == null)
    check(launches.take(manualRetry.ticket, replacementLogin, 4) === manualRetry)

    println("Device service startup checks passed")
}
