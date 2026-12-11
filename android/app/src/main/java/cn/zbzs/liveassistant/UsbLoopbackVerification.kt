package cn.zbzs.liveassistant

internal const val USB_RECOVERY_GUIDANCE =
    "在直播页的 USB 送音区先关闭设备通道。确认抖音已释放麦克风后，验证 USB 麦克风回送，再重新连接。回到直播页完成开播检查并手动恢复。"

internal enum class UsbRecoveryStep(val instruction: String, val action: String? = null) {
    CLOSE_CHANNEL("设备通道仍开启或正在连接。关闭后，请确认抖音已释放麦克风，再验证 USB 回送。", "关闭设备通道"),
    VERIFY_LOOPBACK("请检查 USB 接线并确认抖音已释放麦克风，再验证回送。", "验证 USB 麦克风回送"),
    CONNECT_CHANNEL("USB 回送已通过。连接设备通道后，回到直播页手动开始或恢复。", "登记设备并连接"),
    CONNECTING("正在连接设备通道。连接就绪后，回到直播页核对场次。"),
    READY("设备通道已连接，USB 回送已通过。回到直播页完成检查并手动操作。"),
    OFFLINE_CHECK("离线 USB 自检。验证回送前，请确认抖音已释放麦克风。", "验证 USB 麦克风回送"),
}

internal fun usbRecoveryStep(channelOpen: Boolean, connected: Boolean, usbVerified: Boolean,
                             canConnect: Boolean): UsbRecoveryStep = when {
    channelOpen && (!usbVerified || !canConnect) -> UsbRecoveryStep.CLOSE_CHANNEL
    channelOpen && !connected -> UsbRecoveryStep.CONNECTING
    channelOpen -> UsbRecoveryStep.READY
    !canConnect -> UsbRecoveryStep.OFFLINE_CHECK
    !usbVerified -> UsbRecoveryStep.VERIFY_LOOPBACK
    else -> UsbRecoveryStep.CONNECT_CHANNEL
}

internal class UsbLoopbackPermission<Scope : Any> {
    private class Request<Scope>(val scope: Scope?, val visit: Long, val stopVersion: Int, var cancelled: Boolean = false)
    private var request: Request<Scope>? = null

    fun begin(scope: Scope?, visit: Long, stopVersion: Int): Boolean {
        if (request != null) return false
        request = Request(scope, visit, stopVersion)
        return true
    }

    fun cancel() {
        // Keep the request slot until Android returns its callback for this permission code.
        request?.cancelled = true
    }

    fun take(scope: Scope?, visit: Long?, stopVersion: Int): Boolean {
        val requested = request ?: return false
        request = null
        return !requested.cancelled && requested.scope === scope && requested.visit == visit &&
            requested.stopVersion == stopVersion
    }
}

internal class UsbLoopbackInputRoute(private val expectedDeviceId: Int) {
    @Volatile private var changed = false

    fun matches(deviceId: Int?): Boolean {
        if (deviceId != expectedDeviceId) changed = true
        return !changed
    }
}

internal class UsbLoopbackVerification {
    class Attempt internal constructor(val ports: Pair<Int, Int>?)

    private var pending: Attempt? = null
    private var verified: Attempt? = null

    @Synchronized fun begin(ports: Pair<Int, Int>?): Attempt {
        verified = null
        return Attempt(ports).also { pending = it }
    }

    @Synchronized fun isPending(attempt: Attempt): Boolean = pending === attempt

    @Synchronized fun cancel(attempt: Attempt) {
        if (pending === attempt) pending = null
    }

    @Synchronized fun cancelPending() {
        pending = null
    }

    @Synchronized fun complete(attempt: Attempt, currentPorts: Pair<Int, Int>?): Boolean {
        if (pending !== attempt) return false
        pending = null
        if (currentPorts == null || currentPorts != attempt.ports) return false
        verified = attempt
        return true
    }

    @Synchronized fun verification(ports: Pair<Int, Int>?): Attempt? = verified?.takeIf { it.ports == ports }

    @Synchronized fun isCurrent(proof: Attempt): Boolean = verified === proof

    @Synchronized fun invalidate(proof: Attempt): Boolean {
        if (verified !== proof) return false
        verified = null
        return true
    }

    fun matches(ports: Pair<Int, Int>?): Boolean = verification(ports) != null

    @Synchronized fun removePorts(ids: List<Int>) {
        fun Pair<Int, Int>.affected() = first in ids || second in ids
        if (pending?.ports?.affected() == true) pending = null
        if (verified?.ports?.affected() == true) verified = null
    }
}
