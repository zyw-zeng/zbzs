package cn.zbzs.liveassistant

import java.time.OffsetDateTime

internal fun sceneUsesLocalDevice(localId: String, sceneDeviceId: String): Boolean =
    localId.isNotEmpty() && sceneDeviceId == localId

internal fun deviceTransferWaiting(readyAt: String, serverAsOf: String): Boolean {
    if (readyAt.isEmpty()) return false
    val ready = runCatching { OffsetDateTime.parse(readyAt).toInstant() }.getOrNull()
    val observed = runCatching { OffsetDateTime.parse(serverAsOf).toInstant() }.getOrNull()
    return ready == null || observed == null || observed < ready
}
