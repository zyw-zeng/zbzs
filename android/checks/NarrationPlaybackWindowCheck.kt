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

    println("Narration playback window checks passed")
}
