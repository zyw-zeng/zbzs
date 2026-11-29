package cn.zbzs.liveassistant

internal val terminalSceneStates = setOf("ended", "failed", "interrupted")
private val occupiedSceneStates = setOf("starting", "active", "paused", "stopping")

internal data class LocalSceneIdentity(val id: String, val deviceId: String, val source: String, val status: String) {
    fun maySendControls(): Boolean = status == "ready" || status in occupiedSceneStates

    fun occupiesDevice(localDeviceId: String): Boolean =
        status in occupiedSceneStates && rememberedId(localDeviceId) != null

    fun rememberedId(localDeviceId: String): String? = id.takeIf {
        it.isNotEmpty() && sceneUsesLocalDevice(localDeviceId, deviceId) &&
            source in setOf("douyinlive", "fixture") && (maySendControls() || status in terminalSceneStates)
    }
}

internal fun <T> chooseRestoredScene(localDeviceId: String, current: T, previousId: String,
                                    identity: (T) -> LocalSceneIdentity, readPrevious: (String) -> T?): T? {
    if (identity(current).occupiesDevice(localDeviceId)) return current
    if (previousId.isEmpty()) return null
    return readPrevious(previousId)?.takeIf { identity(it).rememberedId(localDeviceId) == previousId }
}
