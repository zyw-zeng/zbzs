package cn.zbzs.liveassistant

private data class TestScope(val account: String)
private data class Draft(var entered: String = "")

fun main() {
    val rooms = FactRoomDrafts<TestScope, Draft>()
    val firstLogin = TestScope("merchant")
    val anotherLogin = TestScope("merchant")
    rooms.useScope(firstLogin)
    val a = checkNotNull(rooms.select(firstLogin, "room-a", ::Draft))
    check(rooms.canEdit(firstLogin, "room-a", a, busy = false))
    a.entered = "Room A unsaved wording"
    check(!rooms.canEdit(firstLogin, "room-a", a, busy = true))

    val b = checkNotNull(rooms.select(firstLogin, "room-b", ::Draft))
    check(b.entered.isEmpty())
    check(!rooms.isCurrent(firstLogin, "room-a", a))
    // A failed room B read leaves the prior editor intact without copying its contents.
    check(rooms.select(firstLogin, "room-a", ::Draft) === a)
    check(a.entered == "Room A unsaved wording")
    check(!rooms.isCurrent(firstLogin, "room-b", b))
    check(!rooms.isCurrent(firstLogin, "room-a", a.copy()))

    // A fresh LoginScope can have the same account fields and must still clear local input.
    rooms.useScope(anotherLogin)
    check(rooms.selection(firstLogin) == null)
    check(!rooms.canEdit(firstLogin, "room-a", a, busy = false))
    check(rooms.select(firstLogin, "room-a", ::Draft) == null)
    val fresh = checkNotNull(rooms.select(anotherLogin, "room-a", ::Draft))
    check(fresh !== a && fresh.entered.isEmpty())
    rooms.useScope(null)
    check(rooms.selection(anotherLogin) == null)
    check(!rooms.isCurrent(anotherLogin, "room-a", fresh))
    println("Fact room drafts checks passed.")
}
