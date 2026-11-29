package cn.zbzs.liveassistant

import org.json.JSONArray
import org.json.JSONObject

internal data class NarrationEditor(
    val roomId: String,
    val draft: NarrationDraft,
    val saved: ApiReply?,
    val needsRefresh: Boolean = false
)

internal data class NarrationDraft(
    val label: String = "",
    val linesText: String = "",
    val intervalText: String = "30",
    val windowStartText: String = "",
    val windowEndText: String = ""
) {
    fun playbackWindow(): Pair<String, String>? {
        val start = windowStartText.trim()
        val end = windowEndText.trim()
        if (start.isEmpty() && end.isEmpty()) return null
        require(start.isNotEmpty() && end.isNotEmpty()) { "请同时填写开始和结束时间，或同时留空" }
        require(CLOCK_TIME.matches(start) && CLOCK_TIME.matches(end)) { "请输入有效的 24 小时时间（HH:mm）" }
        require(start != end) { "开始和结束时间必须不同" }
        return start to end
    }

    fun payload(): JSONObject {
        val title = label.trim()
        val lines = linesText.lineSequence().map(String::trim).filter(String::isNotEmpty).toList()
        val interval = intervalText.trim().toIntOrNull()
        require(title.codePointCount(0, title.length) in 1..80) { "讲解名称须为 1 至 80 字" }
        require(lines.size in 1..30) { "请填写 1 至 30 句讲解，每行一句" }
        val longLine = lines.indexOfFirst { it.codePointCount(0, it.length) > 28 }
        require(longLine == -1) { "第 ${longLine + 1} 句讲解超过 28 字" }
        require(interval != null && interval in 0..3600) { "每轮间隔须为 0 至 3600 秒的整数" }
        val window = playbackWindow()?.let { (start, end) -> json("start" to start, "end" to end) }
        return json("label" to title, "lines" to JSONArray(lines), "interval_seconds" to interval,
            "playback_window" to window)
    }

    companion object {
        private val CLOCK_TIME = Regex("(?:[01][0-9]|2[0-3]):[0-5][0-9]")

        fun from(item: JSONObject): NarrationDraft {
            val lines = item.optJSONArray("lines")
            val text = if (lines == null) "" else (0 until lines.length()).joinToString("\n") { lines.optString(it) }
            val window = item.optJSONObject("playback_window")
            return NarrationDraft(item.text("label"), text, item.text("interval_seconds").ifEmpty { "30" },
                window?.text("start").orEmpty(), window?.text("end").orEmpty())
        }
    }
}
