package cn.zbzs.liveassistant

fun main() {
    fun window(start: String, end: String) = NarrationDraft(windowStartText = start, windowEndText = end).playbackWindow()

    check(window("", "  ") == null) { "Clearing both times must restore all-day playback" }
    check(window(" 09:00 ", "18:30") == ("09:00" to "18:30")) { "A daytime window must retain both normalized times" }
    check(window("23:30", "00:00") == ("23:30" to "00:00")) { "An overnight window must retain the next-day end" }

    val invalid = listOf("09:00" to "", "" to "18:00", "08:00" to "08:00", "8:00" to "18:00",
        "24:00" to "00:00", "07:60" to "18:00", "07:00" to "18:00:00")
    for ((start, end) in invalid) {
        check(runCatching { window(start, end) }.exceptionOrNull() is IllegalArgumentException) {
            "An incomplete, equal, or malformed window must be rejected: $start to $end"
        }
    }

    val login = Any()
    val rooms = RoomDrafts<Any, NarrationEditor>()
    rooms.useScope(login)
    fun room(owner: Any, id: String) = checkNotNull(rooms.select(owner, id) { NarrationEditor(id, id) })
    val a = room(login, "room-a")
    a.loadLatest(null)
    check(a.loaded && a.saved == null)
    val entered = NarrationDraft("样机讲解", "先讲规格\n再讲使用方式", "15", "23:30", "00:30")
    a.draft = entered
    a.requestKey = "signature-a" to "request-a"
    val b = room(login, "room-b")
    check(!b.loaded && b.draft == NarrationDraft())
    b.readFailed = true
    check(room(login, "room-a") === a && a.draft == entered)
    b.loadLatest(null)
    check(b.loaded && !b.readFailed && b.draft == NarrationDraft())
    room(login, "room-b")
    check(!rooms.isCurrent(login, "room-a", a))
    check(room(login, "room-a") === a)
    a.needsRefresh = true
    a.loadLatest(null)
    check(!a.needsRefresh && a.draft == entered && a.requestKey?.second == "request-a")
    a.writeDenied = true
    check(!a.canWrite(authorized = true))
    a.writeDenied = false
    check(a.canWrite(authorized = true) && !a.canWrite(authorized = false))
    check(!rooms.canEdit(login, "room-a", a, busy = true))
    val otherLogin = Any()
    rooms.useScope(otherLogin)
    check(!rooms.isCurrent(login, "room-a", a))
    check(room(otherLogin, "room-a").draft == NarrationDraft())

    println("Narration playback window checks passed")
}
