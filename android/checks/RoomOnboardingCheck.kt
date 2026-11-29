package cn.zbzs.liveassistant

import java.io.IOException

fun main() {
    check(eligibleRoomChoice(emptyList(), null) == null)
    check(eligibleRoomChoice(listOf("only-room"), null) == 0)
    check(eligibleRoomChoice(listOf("one", "two"), null) == null)
    check(eligibleRoomChoice(listOf("one", "two"), "two") == 1)
    check(eligibleRoomChoice(listOf("two", "one"), "two") == 0)
    check(eligibleRoomChoice(listOf("other"), "removed") == null)

    val transient = IOException("503")
    val unauthorized = IOException("401")
    val settingsUnavailable = readRoomConfigurationParts<String, String>(
        readSettings = { throw transient }, readRooms = { listOf("granted") }, abort = { it === unauthorized },
    )
    check(settingsUnavailable.settings == null && settingsUnavailable.rooms == listOf("granted"))
    val roomsUnavailable = readRoomConfigurationParts<String, String>(
        readSettings = { "settings-v2" }, readRooms = { throw transient }, abort = { it === unauthorized },
    )
    check(roomsUnavailable.settings == "settings-v2" && roomsUnavailable.rooms == null)
    val noneAuthorized = readRoomConfigurationParts<String, String>(
        readSettings = { throw transient }, readRooms = { emptyList() }, abort = { it === unauthorized },
    )
    check(noneAuthorized.rooms?.isEmpty() == true)
    check(runCatching {
        readRoomConfigurationParts<String, String>(readSettings = { throw unauthorized },
            readRooms = { error("Unauthorized reads must stop before the second fetch") }, abort = { it === unauthorized })
    }.exceptionOrNull() === unauthorized)
    println("Room onboarding checks passed.")
}
