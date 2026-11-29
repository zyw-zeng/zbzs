package cn.zbzs.liveassistant

fun main() {
    val slot = PlaybackDeliverySlot<Any>()
    val first = Any()
    val next = Any()
    slot.current = first

    slot.finish(first) {
        check(slot.current == null) { "The next task must find a free slot as soon as a terminal ACK is sent" }
        slot.current = next
    }
    check(slot.current === next) { "The next delivery must remain active after the previous completion" }

    slot.finish(first) { error("A stale delivery must not send a terminal ACK") }
    check(slot.current === next) { "A stale completion must not release a newer delivery" }

    var finalAcks = 0
    slot.finish(next) { finalAcks++ }
    slot.finish(next) { finalAcks++ }
    check(slot.current == null && finalAcks == 1) { "A completed delivery releases the slot and ACKs exactly once" }

    println("Playback delivery checks passed")
}
