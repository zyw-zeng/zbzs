package cn.zbzs.liveassistant

fun main() {
    check(!deviceHeartbeatExpired(0, 8_000))
    check(!deviceHeartbeatExpired(1_000, 4_999))
    check(deviceHeartbeatExpired(1_000, 5_000))
    check(deviceHeartbeatExpired(1_000, 9_000))
    // An idle heartbeat ACK refreshes the same server signal clock as a playback lease.
    check(!deviceHeartbeatExpired(4_950, 5_000))
    check(deviceHeartbeatExpired(4_950, 8_950))

    val receivedAt = 1_000L
    val deadline = deviceLeaseDeadline(receivedAt, 2_200)
    check(deadline == 2_850L)
    check(!deviceHeartbeatExpired(receivedAt, deadline))
    check(deviceHeartbeatExpired(receivedAt, 5_200L))
    check(deviceLeaseDeadline(receivedAt, 100_000) == 6_650L)
    println("Device heartbeat watchdog checks passed.")
}
