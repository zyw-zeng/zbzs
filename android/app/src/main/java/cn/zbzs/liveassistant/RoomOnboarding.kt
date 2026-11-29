package cn.zbzs.liveassistant

internal fun eligibleRoomChoice(available: List<String>, previous: String?): Int? =
    if (previous == null) available.indices.singleOrNull() else available.indexOf(previous).takeIf { it >= 0 }
