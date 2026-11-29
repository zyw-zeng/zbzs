package cn.zbzs.liveassistant

fun main() {
    check(eligibleRoomChoice(emptyList(), null) == null)
    check(eligibleRoomChoice(listOf("only-room"), null) == 0)
    check(eligibleRoomChoice(listOf("one", "two"), null) == null)
    check(eligibleRoomChoice(listOf("one", "two"), "two") == 1)
    check(eligibleRoomChoice(listOf("two", "one"), "two") == 0)
    check(eligibleRoomChoice(listOf("other"), "removed") == null)
    println("Room onboarding checks passed.")
}
