package cn.zbzs.liveassistant

fun main() {
    val editor = NarrationEditor("room-a", "房间A")
    check(editor.confirmedCount() == 0) { "A fresh editor must have zero confirmed lines" }
    check(editor.lines.isEmpty() && !editor.loaded) { "A fresh editor must have no lines and be unloaded" }
    editor.products = emptyList()
    check(editor.products?.isEmpty() == true) { "Empty products must remain empty" }

    println("Narration editor checks passed")
}
