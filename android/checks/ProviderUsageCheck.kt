package cn.zbzs.liveassistant

fun main() {
    val usage = ProviderUsageSnapshot("own-workspace", "2026-11-29", "2026-11-28T16:15:00+00:00",
        "2026-11-29T16:00:00Z", ProviderUsageCount(9, null), ProviderUsageCount(1, 0))
    val lines = checkNotNull(providerUsageLines("own-workspace", usage.copy(commentCount = 12)))
    check(lines.any { "北京时间 2026-11-29" in it })
    check(lines.any { "今日评论  12 条" in it })
    check(lines.any { "2026-11-29 00:15:00" in it })
    check(lines.any { "2026-11-30 00:00:00" in it })
    check(lines.any { "MiniMax" in it && "已尝试 9 次" in it && "无每日上限" in it })
    check(lines.any { "DeepSeek" in it && "已尝试 1 次" in it && "每日上限 0 次" in it && "暂停新调用" in it })

    val lowered = checkNotNull(providerUsageLines("own-workspace", usage.copy(minimax = ProviderUsageCount(9, 5))))
    check(lowered.any { "MiniMax" in it && "已尝试 9 次" in it && "每日上限 5 次" in it && "额度已用完" in it })
    val remaining = checkNotNull(providerUsageLines("own-workspace", usage.copy(deepseek = ProviderUsageCount(1, 2))))
    check(remaining.any { "DeepSeek" in it && "每日上限 2 次" in it && "额度已用完" !in it })

    check(providerUsageLines("other-workspace", usage) == null)
    check(providerUsageLines("own-workspace", usage.copy(businessDay = "2026-11-28")) == null)
    check(providerUsageLines("own-workspace", usage.copy(asOf = "2026-11-28T16:15:00")) == null)
    check(providerUsageLines("own-workspace", usage.copy(resetAt = usage.asOf)) == null)
    check(providerUsageLines("own-workspace", usage.copy(deepseek = ProviderUsageCount(-1, 10))) == null)
    check(providerUsageLines("own-workspace", usage.copy(minimax = ProviderUsageCount(0, -1))) == null)
    println("Provider usage checks passed.")
}
