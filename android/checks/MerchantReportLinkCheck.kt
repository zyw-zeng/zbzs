package cn.zbzs.liveassistant

import java.net.URI

fun main() {
    val release = ServiceOriginPolicy("https://live.example", debug = false)
    val origin = "https://LIVE.example:443/"
    val id = "a931ada2-2794-4df5-bb7c-8e20105e7551"
    check(release.merchantReportUrl(origin) == "https://live.example/#/merchant/reports")
    val detail = URI(checkNotNull(release.merchantReportUrl(origin, id.uppercase())))
    check(detail.scheme == "https" && detail.host == "live.example" && detail.rawPath == "/")
    check(detail.rawQuery == null && detail.rawUserInfo == null)
    check(detail.rawFragment == "/merchant/reports?session_id=$id")

    for (invalid in listOf("", "1-1-1-1-1", " $id", "$id&token=bad", "$id#/admin")) {
        check(release.merchantReportUrl(origin, invalid) == null)
    }
    for (invalid in listOf("https://other.example", "https://name@live.example", "https://live.example?token=bad")) {
        check(release.merchantReportUrl(invalid, id) == null)
    }
    val debug = ServiceOriginPolicy("", debug = true)
    check(debug.merchantReportUrl("http://127.0.0.1:8010/", id) ==
        "http://127.0.0.1:8010/#/merchant/reports?session_id=$id")
    check(debug.merchantReportUrl("http://public.example") == null)
    println("Merchant report link checks passed.")
}
