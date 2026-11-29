package cn.zbzs.liveassistant

private const val IDLE_AUTH_INTERVAL_MS = 15_000L

internal class ForegroundAuthChecks<Scope : Any> {
    data class Probe<Scope : Any>(val scope: Scope, val visit: Long, val sceneProofVersion: Long)

    private var visitNumber = 0L
    @Volatile var foregroundVisit: Long? = null
        private set
    @Volatile private var login: Scope? = null
    @Volatile private var sceneProofVersion = 0L
    private var idleProbe: Probe<Scope>? = null
    private var latestCheckAt: Long? = null
    private var revoked = false

    fun useLogin(scope: Scope?) {
        if (login === scope) return
        login = scope
        idleProbe = null
        latestCheckAt = null
        revoked = false
    }

    fun ownsLogin(scope: Scope): Boolean = login === scope

    fun enterForeground() {
        foregroundVisit = ++visitNumber
        latestCheckAt = null
    }

    fun leaveForeground() {
        foregroundVisit = null
    }

    fun beginIdle(now: Long, apiScope: Scope?, busy: Boolean, scenePolling: Boolean): Probe<Scope>? {
        val scope = login ?: return null
        val visit = foregroundVisit ?: return null
        val previous = latestCheckAt
        if (scope !== apiScope || busy || scenePolling || idleProbe != null || revoked ||
            previous != null && now - previous < IDLE_AUTH_INTERVAL_MS) return null
        latestCheckAt = now
        return Probe(scope, visit, sceneProofVersion).also { idleProbe = it }
    }

    fun beginAfterSceneFailure(now: Long, scope: Scope, visit: Long, apiScope: Scope?, busy: Boolean,
                               status: Int?): Probe<Scope>? =
        if (status == 401 || scope !== apiScope || foregroundVisit != visit) null
        else beginIdle(now, apiScope, busy, scenePolling = false)

    fun canSend(probe: Probe<Scope>): Boolean =
        login === probe.scope && foregroundVisit == probe.visit && sceneProofVersion == probe.sceneProofVersion

    fun sceneAuthenticated(scope: Scope, visit: Long, now: Long) {
        if (login !== scope || foregroundVisit != visit) return
        latestCheckAt = now
        sceneProofVersion++
    }

    fun finishIdle(probe: Probe<Scope>, status: Int?, apiScope: Scope?): Boolean {
        if (idleProbe !== probe) return false
        idleProbe = null
        confirmRevocation(probe.scope, status, apiScope)
        return status == null && !revoked && canSend(probe) && login === probe.scope && apiScope === probe.scope
    }

    fun confirmRevocation(scope: Scope, status: Int?, apiScope: Scope?): Boolean {
        if (status != 401 || login !== scope || apiScope != null && apiScope !== scope) return false
        revoked = true
        return true
    }

    fun takeRevocation(apiScope: Scope?, credentialsGone: Boolean = false): Scope? {
        val scope = login ?: return null
        if (foregroundVisit == null || apiScope != null && apiScope !== scope) return null
        if (!revoked && !(apiScope == null && credentialsGone)) return null
        revoked = false
        return scope
    }
}
