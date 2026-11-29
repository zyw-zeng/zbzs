package cn.zbzs.liveassistant

fun main() {
    val unconfigured = ServiceOriginPolicy("", debug = false)
    check(!unconfigured.canLogin)
    check(runCatching { unconfigured.loginOrigin("https://other.example") }.exceptionOrNull()?.message == SERVICE_ORIGIN_REQUIRED)
    check(unconfigured.restoreOrigin("https://other.example") == null)

    val release = ServiceOriginPolicy("https://live.example", debug = false)
    check(release.canLogin)
    check(release.loginOrigin("http://127.0.0.1:8010") == "https://live.example")
    check(release.restoreOrigin("https://LIVE.example:443/") == "https://live.example")
    listOf("", "https://other.example", "https://live.example:8443", "http://live.example",
        "https://live.example/path", "https://live.example/path/..", "https://live.example?token=1",
        "https://user@live.example", "https://@live.example").forEach { check(release.restoreOrigin(it) == null) }

    val debug = ServiceOriginPolicy("https://unused.example", debug = true)
    check(debug.canLogin)
    check(debug.loginOrigin("http://127.0.0.1:8010/") == "http://127.0.0.1:8010")
    check(debug.restoreOrigin("http://192.168.1.10:8010") == "http://192.168.1.10:8010")
    check(debug.restoreOrigin("http://public.example") == null)
    check(debug.loginOrigin("https://custom.example") == "https://custom.example")
    println("Android service origin policy checks passed")
}
