package cn.zbzs.liveassistant

fun main() {
    check(replyPreviewQuestion(" 这款杯子多大？ \n") == "这款杯子多大？")
    check(replyPreviewQuestion(" \n ") == null)
    check(replyPreviewQuestion("测试\u0000问题") == null)
    check(replyPreviewQuestion("🙂".repeat(400)) != null)
    check(replyPreviewQuestion("🙂".repeat(401)) == null)

    val asOf = "2026-11-27T16:00:00+00:00"
    check(replyPreviewSnapshotTime("room-a", "room-a", asOf) != null)
    check(replyPreviewSnapshotTime("room-a", "room-b", asOf) == null)
    check(replyPreviewSnapshotTime("room-a", "room-a", asOf.removeSuffix("+00:00")) == null)

    check(replyPreviewRuleLabel("speak", "faq_match")?.contains("常用回复") == true)
    check(replyPreviewRuleLabel("speak", "product_fact_match")?.contains("商品事实") == true)
    check(replyPreviewRuleLabel("fallback", "ambiguous_faq")?.contains("多条") == true)
    check(replyPreviewRuleLabel("fallback", "ambiguous_fact")?.contains("多条") == true)
    check(replyPreviewRuleLabel("fallback", "fact_expired")?.contains("到期") == true)
    check(replyPreviewRuleLabel("fallback", "no_match")?.contains("兜底") == true)
    check(replyPreviewRuleLabel("speak", "no_match") == null)
    check(replyPreviewRuleLabel("fallback", "unexpected") == null)
    val protectedComments = mapOf(
        "comment_complaint" to "涉及投诉或争议",
        "comment_private_data" to "涉及个人信息",
        "comment_safety" to "涉及安全风险",
    )
    for ((reason, expected) in protectedComments) {
        check(replyPreviewRuleLabel("fallback", reason) == "规则建议兜底话术 · $expected")
        check(replyPreviewRuleLabel("speak", reason) == null)
    }

    check(replyPreviewEvidenceLabel("faq", 3, "", "") == "已发布依据 · 常用回复 · 版本 3")
    check(replyPreviewEvidenceLabel("product_fact", 2, "水杯", "规格") == "已发布依据 · 水杯 · 规格 · 版本 2")
    check(replyPreviewEvidenceLabel("product_fact", 0, "水杯", "规格") == null)

    check(replyPreviewModelLines("off", "disabled", emptyList())?.single()?.contains("关闭") == true)
    check(replyPreviewModelLines("assist", "forbidden", emptyList())?.single()?.contains("授权") == true)
    check(replyPreviewModelLines("observe", "model_sensitive_input", emptyList())?.single()?.contains("安全规则") == true)
    check(replyPreviewModelLines("assist", "no_candidate", emptyList())?.single()?.contains("没有候选") == true)
    check(replyPreviewModelLines("assist", "not_applicable", emptyList())?.single()?.contains("规则已决定") == true)
    val eligible = checkNotNull(replyPreviewModelLines("assist", "eligible", listOf("体积", "规格")))
    check(eligible.first().contains("本地候选"))
    check(eligible.last().endsWith("体积、规格"))
    check(replyPreviewModelLines("observe", "eligible", emptyList()) == null)
    check(replyPreviewModelLines("observe", "eligible", List(9) { "规格 $it" }) == null)
    check(replyPreviewModelLines("other", "eligible", listOf("规格")) == null)
    println("Reply preview checks passed.")
}
