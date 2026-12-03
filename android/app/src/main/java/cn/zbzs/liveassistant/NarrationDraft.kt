package cn.zbzs.liveassistant

import org.json.JSONObject

internal class NarrationEditor(val roomId: String, var roomLabel: String) {
    var products: List<JSONObject>? = null
    var productId: String = ""
    var productLabel: String = ""
    var lines: List<JSONObject> = emptyList()
    var loaded = false
    var readFailed = false

    fun confirmedCount(): Int = lines.count { it.text("status") == "confirmed" }
}
