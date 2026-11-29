package cn.zbzs.liveassistant

import java.time.OffsetDateTime

internal fun sceneUsesLocalDevice(localId: String, sceneDeviceId: String): Boolean =
    localId.isNotEmpty() && sceneDeviceId == localId

internal data class DeviceTransferVisit<Scope : Any>(
    val scope: Scope, val deviceId: String, val visit: Long, val viewEpoch: Int, val approval: SceneActivationApproval,
) {
    fun matches(currentScope: Scope?, localDeviceId: String, currentVisit: Long?, currentViewEpoch: Int,
                currentApproval: SceneActivationApproval): Boolean =
        scope === currentScope && sceneUsesLocalDevice(deviceId, localDeviceId) && visit == currentVisit &&
            viewEpoch == currentViewEpoch && approval == currentApproval
}

internal fun deviceTransferWaiting(readyAt: String, serverAsOf: String): Boolean {
    if (readyAt.isEmpty()) return false
    val ready = runCatching { OffsetDateTime.parse(readyAt).toInstant() }.getOrNull()
    val observed = runCatching { OffsetDateTime.parse(serverAsOf).toInstant() }.getOrNull()
    return ready == null || observed == null || observed < ready
}
