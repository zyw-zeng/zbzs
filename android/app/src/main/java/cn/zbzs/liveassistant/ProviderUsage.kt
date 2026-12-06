package cn.zbzs.liveassistant

import java.time.OffsetDateTime
import java.time.ZoneId
import java.time.format.DateTimeFormatter
import java.util.Locale

internal data class ProviderUsageCount(val used: Long, val limit: Long?) {
    fun label(provider: String): String? {
        if (used < 0 || (limit != null && limit < 0)) return null
        val availability = when {
            limit == null -> "无每日上限"
            limit == 0L -> "每日上限 0 次 · 暂停新调用"
            used >= limit -> "每日上限 $limit 次 · 额度已用完"
            else -> "每日上限 $limit 次"
        }
        return "$provider  已尝试 $used 次 · $availability"
    }
}

internal data class ProviderUsageSnapshot(val workspaceId: String, val businessDay: String, val asOf: String,
                                          val resetAt: String, val minimax: ProviderUsageCount, val deepseek: ProviderUsageCount,
                                          val commentCount: Long? = null)

private val usageTimeZone = ZoneId.of("Asia/Shanghai")
private val usageClock = DateTimeFormatter.ofPattern("uuuu-MM-dd HH:mm:ss", Locale.ROOT).withZone(usageTimeZone)

internal fun providerUsageLines(workspaceId: String, snapshot: ProviderUsageSnapshot): List<String>? {
    if (workspaceId.isEmpty() || workspaceId != snapshot.workspaceId) return null
    val readAt = runCatching { OffsetDateTime.parse(snapshot.asOf).toInstant() }.getOrNull() ?: return null
    val resetAt = runCatching { OffsetDateTime.parse(snapshot.resetAt).toInstant() }.getOrNull() ?: return null
    val day = readAt.atZone(usageTimeZone).toLocalDate()
    if (day.toString() != snapshot.businessDay || !resetAt.isAfter(readAt)) return null
    val speech = snapshot.minimax.label("MiniMax 语音") ?: return null
    val model = snapshot.deepseek.label("DeepSeek 模型") ?: return null
    return buildList {
        add("北京时间 $day")
        snapshot.commentCount?.takeIf { it >= 0 }?.let { add("今日评论  $it 条") }
        add(speech)
        add(model)
        add("重置时间  ${usageClock.format(resetAt)}")
        add("读取时间  ${usageClock.format(readAt)}")
    }
}
