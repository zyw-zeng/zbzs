package cn.zbzs.liveassistant

import okhttp3.Call
import okhttp3.Request

internal const val ROOM_SOURCE_CHECK_SECONDS = 10

internal class RoomSourceCheckCancellation(private val transport: Call.Factory) : Call.Factory {
    @Volatile private var cancelled = false
    @Volatile private var activeCall: Call? = null

    fun canSend(): Boolean = !cancelled

    override fun newCall(request: Request): Call = transport.newCall(request).also { call ->
        activeCall = call
        if (cancelled) call.cancel()
    }

    fun cancel() {
        cancelled = true
        activeCall?.cancel()
    }
}

internal data class SourceCheckObservation(val receivedAt: String, val sourceAt: String?, val fresh: Boolean)

internal data class RoomSourceCheckSnapshot(val roomId: String, val asOf: String, val windowSeconds: Int,
                                            val probe: String, val status: String, val observation: SourceCheckObservation?)

private val sourceProbes = mapOf(
    "online" to "已核对抖音场次在线",
    "offline" to "直播间离线，请在抖音确认是否已经开播。",
    "account_no_room" to "未找到开播账号的直播间，请核对抖音账号。",
    "not_found" to "未找到所选直播间，请核对房间标识。",
    "unknown" to "直播间状态待核对",
    "unavailable" to "暂时无法连接评论源，请稍后重试。",
    "not_configured" to "服务端尚未配置评论源，请联系管理员。",
    "fixture" to "本地联调，本次未探测真实抖音直播间。",
)

private val sourceObservations = mapOf(
    "not_checked" to "本次未进入弹幕观察",
    "received" to "已收到弹幕样本",
    "no_comment" to "观察窗口内未收到弹幕，请让测试观众发一条后再检查。",
    "unverified_comment" to "收到待核对的弹幕样本",
    "not_confirmed" to "观察窗口内未确认连接到所选直播场次。",
    "connection_closed" to "观察连接已断开，请稍后重试。",
    "offline" to "观察期间直播间离线",
    "account_no_room" to "观察期间未找到直播间",
    "ended" to "观察期间直播结束",
    "not_found" to "观察期间未找到所选直播间",
    "unknown" to "观察期间直播状态待核对",
    "unavailable" to "弹幕观察暂不可用，请稍后重试。",
)

internal fun sourceCheckLines(roomId: String, snapshot: RoomSourceCheckSnapshot, localTime: (String) -> String?): List<String>? {
    if (roomId.isEmpty() || snapshot.roomId != roomId || snapshot.windowSeconds != ROOM_SOURCE_CHECK_SECONDS) return null
    val readAt = localTime(snapshot.asOf) ?: return null
    val probe = sourceProbes[snapshot.probe] ?: return null
    val status = sourceObservations[snapshot.status] ?: return null
    if (snapshot.probe != "online" && (snapshot.status != "not_checked" || snapshot.observation != null)) return null
    if (snapshot.status == "received" && snapshot.observation?.fresh != true) return null
    return buildList {
        add("开播探测 · $probe")
        add("弹幕观察 · $status")
        add("观察窗口上限 ${snapshot.windowSeconds} 秒 · 检查时间 $readAt")
        snapshot.observation?.let { item ->
            val receivedAt = localTime(item.receivedAt) ?: return null
            val sourceAt = item.sourceAt?.let { localTime(it) ?: return null }
            if (item.fresh && (sourceAt == null || snapshot.status != "received")) return null
            add(if (item.fresh) "已核实为本次检查期间的新评论" else "样本尚未通过新鲜性校验")
            add("服务端接收时间 $receivedAt")
            if (sourceAt != null) add("来源事件时间 $sourceAt")
        }
    }
}

internal fun sourceCheckFailureMessage(status: Int?): String = when (status) {
    401 -> "登录已失效，请重新登录。"
    403 -> "此账号或房间未获准检查弹幕接入。"
    404, 405 -> "此房间的弹幕检查不可用，可能是房间已变化或服务版本未支持。"
    429 -> "已有检查在进行或请求过于频繁，请稍后重试。"
    else -> "暂时无法检查弹幕接入，请重试。"
}
