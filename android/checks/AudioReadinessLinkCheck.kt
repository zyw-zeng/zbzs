package cn.zbzs.liveassistant

import java.net.URI

fun main() {
    val policy = ServiceOriginPolicy("https://live.example", debug = false)
    val room = "81c63af6-7c20-43eb-8d9e-b21cc7a6be2c"
    val other = "56b37ec5-d18c-4c61-8658-4a5426534b17"
    val link = URI(checkNotNull(policy.merchantAudioReadinessUrl("https://LIVE.example:443/", room.uppercase())))
    check(link.scheme == "https" && link.host == "live.example" && link.rawPath == "/")
    check(link.rawQuery == null && link.rawUserInfo == null)
    check(link.rawFragment == "/merchant?room_id=$room&section=audio-readiness")
    check(policy.merchantAudioReadinessUrl("https://different.example", room) == null)
    check(policy.merchantAudioReadinessUrl("https://live.example", "$room&token=secret") == null)
    check(policy.merchantAudioReadinessUrl("https://live.example", "1-1-1-1-1") == null)
    check(audioReadinessHandoffRoomId(room, room, "available") == room)
    check(audioReadinessHandoffRoomId(room, room, "voice_unavailable") == room)
    check(audioReadinessHandoffRoomId(room, room, "playback_not_authorized") == null)
    check(audioReadinessHandoffRoomId(room, room, "unknown") == null)
    check(audioReadinessHandoffRoomId(room, other, "available") == null)
    println("Audio readiness handoff checks passed.")
}
