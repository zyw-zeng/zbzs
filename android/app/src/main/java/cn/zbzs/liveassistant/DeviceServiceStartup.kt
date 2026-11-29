package cn.zbzs.liveassistant

import java.util.UUID

/** Main-looper handoff between the visible connection request and Android's service command. */
internal class DeviceServiceStartup<Scope : Any> {
    class Launch<Scope : Any>(val ticket: String, val scope: Scope, val deviceId: String, val stopVersion: Int)

    private var pending: Launch<Scope>? = null

    fun hasPending(): Boolean = pending != null

    fun request(scope: Scope, deviceId: String, stopVersion: Int): Launch<Scope> =
        Launch(UUID.randomUUID().toString(), scope, deviceId, stopVersion).also { pending = it }

    fun take(ticket: String?, scope: Scope?, stopVersion: Int): Launch<Scope>? {
        val launch = pending ?: return null
        if (ticket != launch.ticket) return null
        pending = null
        return launch.takeIf { it.scope === scope && it.stopVersion == stopVersion }
    }

    fun discard(ticket: String) {
        if (pending?.ticket == ticket) pending = null
    }

    fun cancel() {
        pending = null
    }
}
