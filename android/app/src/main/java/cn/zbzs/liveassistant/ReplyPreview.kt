package cn.zbzs.liveassistant

import java.time.Instant
import java.time.OffsetDateTime

internal fun replyPreviewQuestion(value: String): String? =
    value.trim().takeIf { '\u0000' !in it && it.codePointCount(0, it.length) in 1..400 }

internal fun replyPreviewSnapshotTime(roomId: String, returnedRoomId: String, asOf: String): Instant? {
    if (roomId.isEmpty() || roomId != returnedRoomId) return null
    return runCatching { OffsetDateTime.parse(asOf).toInstant() }.getOrNull()
}

internal fun protectedCommentReasonLabel(reason: String): String? = when (reason) {
    "comment_complaint" -> "涉及投诉或争议"
    "comment_private_data" -> "涉及个人信息"
    "comment_safety" -> "涉及安全风险"
    else -> null
}

internal fun replyPreviewRuleLabel(action: String, reason: String): String? = when (action) {
    "speak" -> when (reason) {
        "faq_match" -> "规则命中 · 已发布常用回复"
        "product_fact_match" -> "规则命中 · 已发布商品事实"
        else -> null
    }
    "fallback" -> when (reason) {
        "ambiguous_faq" -> "规则建议兜底话术 · 匹配到多条常用回复"
        "ambiguous_fact" -> "规则建议兜底话术 · 匹配到多条商品事实"
        "fact_expired" -> "规则建议兜底话术 · 对应商品事实已到期"
        "no_match" -> "规则建议兜底话术 · 未命中已发布内容"
        else -> protectedCommentReasonLabel(reason)?.let { "规则建议兜底话术 · $it" }
    }
    else -> null
}

internal fun replyPreviewEvidenceLabel(type: String, revision: Int, product: String, topic: String): String? {
    if (revision <= 0) return null
    val source = when (type) {
        "faq" -> "常用回复"
        "product_fact" -> if (product.isNotBlank() && topic.isNotBlank()) "$product · $topic" else return null
        else -> return null
    }
    return "已发布依据 · $source · 版本 $revision"
}

internal fun replyPreviewModelLines(mode: String, status: String, candidateTopics: List<String>): List<String>? {
    val modeLabel = when (mode) {
        "off" -> "关闭"
        "observe" -> "仅记录"
        "assist" -> "播报已审回复"
        else -> return null
    }
    val statusLabel = when (status) {
        "not_applicable" -> "规则已决定，无需评估候选"
        "disabled" -> "已关闭"
        "forbidden" -> "房间未获模型授权"
        "model_sensitive_input" -> "输入触发安全规则"
        "no_candidate" -> "没有候选主题"
        "eligible" -> "已找到本地候选"
        else -> return null
    }
    val label = "模型设置 · $modeLabel（$statusLabel）"
    if (status != "eligible") return listOf(label)
    if (candidateTopics.size !in 1..8 || candidateTopics.any(String::isBlank)) return null
    return listOf(label, "候选主题 · ${candidateTopics.joinToString("、")}")
}
