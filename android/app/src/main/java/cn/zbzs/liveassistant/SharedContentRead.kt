package cn.zbzs.liveassistant

internal enum class SharedContentReadState { NOT_LOADED, LOADING, CURRENT, STALE, UNAVAILABLE }

internal class SharedContentRead<Scope : Any> {
    data class Request<Scope : Any>(val scope: Scope, val visit: Long)

    @Volatile private var active: Request<Scope>? = null
    private var failed = false
    var hasSnapshot = false
        private set

    val state: SharedContentReadState
        get() = when {
            active != null -> SharedContentReadState.LOADING
            failed && hasSnapshot -> SharedContentReadState.STALE
            failed -> SharedContentReadState.UNAVAILABLE
            hasSnapshot -> SharedContentReadState.CURRENT
            else -> SharedContentReadState.NOT_LOADED
        }

    fun begin(scope: Scope, visit: Long): Request<Scope>? {
        if (active?.let { it.scope === scope && it.visit == visit } == true) return null
        return Request(scope, visit).also { active = it }
    }

    fun canSend(request: Request<Scope>, scope: Scope?, visit: Long?): Boolean =
        active === request && request.scope === scope && request.visit == visit

    fun finish(request: Request<Scope>, scope: Scope?, visit: Long?, success: Boolean): Boolean {
        if (!canSend(request, scope, visit)) return false
        if (success) recordSnapshot()
        else markStale()
        return true
    }

    fun discardPending() {
        active = null
    }

    fun markStale() {
        discardPending()
        failed = true
    }

    fun recordSnapshot() {
        discardPending()
        failed = false
        hasSnapshot = true
    }

    fun reset() {
        discardPending()
        failed = false
        hasSnapshot = false
    }
}
