package cn.zbzs.liveassistant

internal fun ServiceOriginPolicy.merchantReportUrl(origin: String, sessionId: String? = null): String? {
    val server = restoreOrigin(origin) ?: return null
    val id = sessionId?.let { diagnosticId(it) ?: return null }
    val detail = id?.let { "?session_id=$it" }.orEmpty()
    return "$server/#/merchant/reports$detail"
}
