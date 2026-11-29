package cn.zbzs.liveassistant

internal const val DEVICE_HEARTBEAT_TIMEOUT_MS = 4_000L
internal const val DEVICE_LEASE_CLOCK_MARGIN_MS = 350L

internal fun deviceHeartbeatExpired(lastServerSignal: Long, now: Long): Boolean =
    lastServerSignal > 0 && now - lastServerSignal >= DEVICE_HEARTBEAT_TIMEOUT_MS

internal fun deviceLeaseDeadline(receivedAt: Long, remainingMs: Long): Long =
    receivedAt + minOf(remainingMs, 6_000L) - DEVICE_LEASE_CLOCK_MARGIN_MS
