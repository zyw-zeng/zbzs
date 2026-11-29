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
    println("FAQ room selection checks passed.")
}
