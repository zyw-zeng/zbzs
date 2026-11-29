package cn.zbzs.liveassistant

internal fun ServiceOriginPolicy.merchantAudioReadinessUrl(origin: String, roomId: String): String? {
    val server = restoreOrigin(origin) ?: return null
    val room = diagnosticId(roomId) ?: return null
    return "$server/#/merchant?room_id=$room&section=audio-readiness"
}

internal fun audioReadinessHandoffRoomId(roomId: String, snapshotRoomId: String, status: String): String? =
    if (roomId == snapshotRoomId && (status == "available" || status == "voice_unavailable")) diagnosticId(roomId) else null
