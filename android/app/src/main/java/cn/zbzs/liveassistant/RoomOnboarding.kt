package cn.zbzs.liveassistant

import java.io.IOException

internal fun eligibleRoomChoice(available: List<String>, previous: String?): Int? =
    if (previous == null) available.indices.singleOrNull() else available.indexOf(previous).takeIf { it >= 0 }

internal data class RoomConfigurationRead<Settings, Room>(val settings: Settings?, val rooms: List<Room>?)

internal fun <Settings, Room> readRoomConfigurationParts(
    readSettings: () -> Settings, readRooms: () -> List<Room>, abort: (IOException) -> Boolean,
): RoomConfigurationRead<Settings, Room> {
    fun <T> read(block: () -> T): T? = try {
        block()
    } catch (error: IOException) {
        if (abort(error)) throw error
        null
    }
    return RoomConfigurationRead(read(readSettings), read(readRooms))
}
