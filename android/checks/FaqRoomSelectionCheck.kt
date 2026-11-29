package cn.zbzs.liveassistant

fun main() {
    val roomA = FaqRoomTarget("room-a", "直播间 A")
    val roomB = FaqRoomTarget("room-b", "直播间 B")
    val rooms = listOf(roomA, roomB)
    check(faqRoomSelection(rooms, bound = null, defaultId = "room-a") == FaqRoomSelection(roomA, true))
    check(faqRoomSelection(rooms, bound = null, defaultId = "").target == null)
    check(faqRoomSelection(listOf(roomB), bound = null, defaultId = "room-a").target == roomB)

    val selected = faqRoomSelection(rooms.reversed(), bound = roomB, defaultId = "room-a")
    check(selected == FaqRoomSelection(roomB, true))
    val unavailable = faqRoomSelection(listOf(roomA), bound = roomB, defaultId = "room-a")
    check(unavailable == FaqRoomSelection(roomB, false))
    check(faqRoomSelection(emptyList(), bound = roomB, defaultId = "") == unavailable)
    val restored = faqRoomSelection(rooms, bound = unavailable.target, defaultId = "room-a")
    check(restored == selected)

    data class Faq(val id: String, val roomId: String, val question: String)
    val identicalQuestions = listOf(Faq("faq-a", roomA.id, "包邮吗"), Faq("faq-b", roomB.id, "包邮吗"))
    val currentRoomFaqs = identicalQuestions.filter { faqRoomMatches(roomB.id, it.roomId) }
    check(currentRoomFaqs.map(Faq::id) == listOf("faq-b"))
    check(!faqRoomMatches(roomB.id, roomA.id) && !faqRoomMatches("", ""))

    val blank = FaqDraft()
    val unsubmitted = blank.copy(question = "包邮吗", answer = "这个房间的未保存答复")
    check(!blank.hasUnsavedChanges() && unsubmitted.hasUnsavedChanges())
    check(!blank.copy(question = "  ", answer = "\n").hasUnsavedChanges())
    val loaded = blank.withServerVersion("包邮吗", "标准答复", "v1", keepInput = false)
    check(!loaded.hasUnsavedChanges() && loaded.answer == "标准答复" && loaded.etag == "v1")
    val editing = loaded.copy(answer = "修改后的答复")
    check(editing.hasUnsavedChanges())
    check(!loaded.copy(answer = " 标准答复\n").hasUnsavedChanges())
    val latestVersion = editing.withServerVersion("包邮吗", "网页更新了答复", "v2", keepInput = true)
    check(latestVersion.answer == editing.answer && latestVersion.etag == "v2" && latestVersion.hasUnsavedChanges())
    val saved = latestVersion.withServerVersion("包邮吗", editing.answer, "v3", keepInput = true)
    check(saved.answer == editing.answer && saved.etag == "v3" && !saved.hasUnsavedChanges())
    val withdrawn = editing.withServerVersion("包邮吗", "标准答复", "v4", keepInput = true)
    check(withdrawn.answer == editing.answer && withdrawn.hasUnsavedChanges())
    val replaced = editing.withServerVersion("几天发货", "三天内", null, keepInput = false)
    check(replaced.question == "几天发货" && replaced.answer == "三天内" && replaced.needsRefresh && !replaced.hasUnsavedChanges())
    println("FAQ room selection checks passed.")
}
