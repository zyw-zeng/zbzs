package cn.zbzs.liveassistant

internal fun ServiceOriginPolicy.merchantReportUrl(origin: String, sessionId: String? = null, taskId: String? = null): String? {
    val server = restoreOrigin(origin) ?: return null
    val id = sessionId?.let { diagnosticId(it) ?: return null }
    val detail = if (id == null) "" else buildString {
        append("?session_id=$id")
        taskId?.let(::diagnosticId)?.let { append("&task_id=$it") }
    }
    return "$server/#/merchant/reports$detail"
}
