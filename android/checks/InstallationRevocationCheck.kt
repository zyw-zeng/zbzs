package cn.zbzs.liveassistant

import java.io.IOException

fun main() {
    val firstLogin = LoginScope("https://example.test")
    val secondLogin = LoginScope("https://example.test")

    firstLogin.recordFailure(IOException("network timeout"))
    firstLogin.recordFailure(ApiError(403, "forbidden", "room_authorization_required"))
    firstLogin.recordFailure(ApiError(401, "login expired", "installation_revoked"))
    check(!firstLogin.installationRevoked) { "Network and unrelated authorization failures must not stop device retries" }

    firstLogin.recordFailure(ApiError(403, "device disabled", "installation_revoked"))
    firstLogin.recordFailure(IOException("later network timeout"))
    check(firstLogin.installationRevoked) { "A confirmed installation revocation must stay terminal for this login" }
    check(!secondLogin.installationRevoked) { "Revocation state must not leak to a replacement login scope" }

    println("Installation revocation checks passed")
}
