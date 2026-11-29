package cn.zbzs.liveassistant

internal const val DEVICE_HEARTBEAT_TIMEOUT_MS = 4_000L

internal fun deviceHeartbeatExpired(lastServerSignal: Long, now: Long): Boolean =
    lastServerSignal > 0 && now - lastServerSignal >= DEVICE_HEARTBEAT_TIMEOUT_MS
