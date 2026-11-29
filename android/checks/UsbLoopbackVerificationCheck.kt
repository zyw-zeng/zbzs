package cn.zbzs.liveassistant

fun main() {
    val readiness = UsbLoopbackVerification()
    val firstRoute = 21 to 22
    val nextRoute = 31 to 32
    check(readiness.complete(readiness.begin(firstRoute), firstRoute))
    check(readiness.matches(firstRoute))
    readiness.cancelPending()
    check(readiness.matches(firstRoute))
    val oldProof = checkNotNull(readiness.verification(firstRoute))
    check(readiness.verification(nextRoute) == null)
    check(readiness.complete(readiness.begin(firstRoute), firstRoute))
    val newProof = checkNotNull(readiness.verification(firstRoute))
    check(!readiness.isCurrent(oldProof))
    check(!readiness.invalidate(oldProof))
    check(readiness.isCurrent(newProof))
    check(readiness.invalidate(newProof))
    check(!readiness.matches(firstRoute))
    check(!readiness.invalidate(newProof))

    check(readiness.complete(readiness.begin(firstRoute), firstRoute))
    val failedRetest = readiness.begin(firstRoute)
    check(!readiness.matches(firstRoute))
    readiness.cancel(failedRetest)
    check(!readiness.complete(failedRetest, firstRoute))
    check(!readiness.matches(firstRoute))

    val superseded = readiness.begin(firstRoute)
    val current = readiness.begin(nextRoute)
    readiness.cancel(superseded)
    check(!readiness.complete(superseded, firstRoute))
    check(readiness.isPending(current))
    check(readiness.complete(current, nextRoute))
    readiness.cancel(current)
    check(readiness.matches(nextRoute))

    val changedDuringTest = readiness.begin(nextRoute)
    check(!readiness.complete(changedDuringTest, firstRoute))
    check(!readiness.matches(nextRoute))
    check(!readiness.complete(changedDuringTest, nextRoute))

    val serviceStartedDuringTest = readiness.begin(nextRoute)
    readiness.cancelPending()
    check(!readiness.complete(serviceStartedDuringTest, nextRoute))
    check(!readiness.matches(nextRoute))

    val unpluggedDuringTest = readiness.begin(firstRoute)
    readiness.removePorts(listOf(firstRoute.second))
    check(!readiness.isPending(unpluggedDuringTest))
    check(!readiness.complete(unpluggedDuringTest, firstRoute))
    check(readiness.complete(readiness.begin(firstRoute), firstRoute))
    readiness.removePorts(listOf(90))
    check(readiness.matches(firstRoute))
    readiness.removePorts(listOf(firstRoute.first))
    check(!readiness.matches(firstRoute))

    check(!readiness.complete(readiness.begin(null), null))
    check(!readiness.matches(null))
    println("USB loopback verification checks passed.")
}
