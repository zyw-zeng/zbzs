package cn.zbzs.liveassistant

internal data class FaqRoomTarget(val id: String, val label: String)
internal data class FaqRoomSelection(val target: FaqRoomTarget?, val canPublish: Boolean)

internal fun faqRoomMatches(targetId: String, itemRoomId: String): Boolean =
    targetId.isNotEmpty() && targetId == itemRoomId

internal fun faqRoomSelection(authorized: List<FaqRoomTarget>, bound: FaqRoomTarget?,
                              defaultId: String): FaqRoomSelection {
    val candidateId = bound?.id ?: defaultId
    val matched = authorized.firstOrNull { faqRoomMatches(candidateId, it.id) }
    val target = matched ?: bound ?: authorized.singleOrNull()
    return FaqRoomSelection(target, target != null && authorized.any { faqRoomMatches(target.id, it.id) })
}
