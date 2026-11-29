package cn.zbzs.liveassistant

internal data class FaqRoomTarget(val id: String, val label: String)
internal data class FaqRoomSelection(val target: FaqRoomTarget?, val canPublish: Boolean)

internal data class FaqDraft(val question: String = "", val answer: String = "", val etag: String? = null,
                             val needsRefresh: Boolean = false, private val savedQuestion: String = "",
                             private val savedAnswer: String = "") {
    fun hasUnsavedChanges(): Boolean = question.trim() != savedQuestion.trim() || answer.trim() != savedAnswer.trim()

    fun withServerVersion(question: String, answer: String, etag: String?, keepInput: Boolean): FaqDraft =
        FaqDraft(if (keepInput) this.question else question, if (keepInput) this.answer else answer,
            etag, etag == null, question, answer)
}

internal fun faqRoomMatches(targetId: String, itemRoomId: String): Boolean =
    targetId.isNotEmpty() && targetId == itemRoomId

internal fun faqRoomSelection(authorized: List<FaqRoomTarget>, bound: FaqRoomTarget?,
                              defaultId: String): FaqRoomSelection {
    val candidateId = bound?.id ?: defaultId
    val matched = authorized.firstOrNull { faqRoomMatches(candidateId, it.id) }
    val target = matched ?: bound ?: authorized.singleOrNull()
    return FaqRoomSelection(target, target != null && authorized.any { faqRoomMatches(target.id, it.id) })
}
