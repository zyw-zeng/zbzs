package cn.zbzs.liveassistant

internal class UsbLoopbackVerification {
    class Attempt internal constructor(val ports: Pair<Int, Int>?)

    private var pending: Attempt? = null
    private var verified: Pair<Int, Int>? = null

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
        verified = currentPorts
        return true
    }

    @Synchronized fun matches(ports: Pair<Int, Int>?): Boolean = ports != null && ports == verified

    @Synchronized fun removePorts(ids: List<Int>) {
        fun Pair<Int, Int>.affected() = first in ids || second in ids
        if (pending?.ports?.affected() == true) pending = null
        if (verified?.affected() == true) verified = null
    }
}
