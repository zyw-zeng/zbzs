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
    val intervalText: String = "30"
) {
    fun payload(): JSONObject {
        val title = label.trim()
        val lines = linesText.lineSequence().map(String::trim).filter(String::isNotEmpty).toList()
        val interval = intervalText.trim().toIntOrNull()
        require(title.codePointCount(0, title.length) in 1..80) { "讲解名称须为 1 至 80 字" }
        require(lines.size in 1..30) { "请填写 1 至 30 句讲解，每行一句" }
        val longLine = lines.indexOfFirst { it.codePointCount(0, it.length) > 28 }
        require(longLine == -1) { "第 ${longLine + 1} 句讲解超过 28 字" }
        require(interval != null && interval in 0..3600) { "每轮间隔须为 0 至 3600 秒的整数" }
        return json("label" to title, "lines" to JSONArray(lines), "interval_seconds" to interval)
    }

    companion object {
        fun from(item: JSONObject): NarrationDraft {
            val lines = item.optJSONArray("lines")
            val text = if (lines == null) "" else (0 until lines.length()).joinToString("\n") { lines.optString(it) }
            return NarrationDraft(item.text("label"), text, item.text("interval_seconds").ifEmpty { "30" })
        }
    }
}
