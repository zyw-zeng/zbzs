package cn.zbzs.liveassistant

import java.time.Instant
import java.time.ZoneId

private val beijingTime = ZoneId.of("Asia/Shanghai")

internal fun accountQualificationText(status: String, validUntil: String): String {
    val state = when (status) {
        "active" -> "有效"
        "expired" -> "已到期"
        "disabled" -> "已停用"
        else -> "待确认"
    }
    val lastDay = runCatching {
        Instant.parse(validUntil).minusNanos(1).atZone(beijingTime).toLocalDate()
    }.getOrNull()
    return "使用资格  $state\n有效期至  " + (lastDay?.let { "$it（北京时间）" } ?: "待确认")
}
