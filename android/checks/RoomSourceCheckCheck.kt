package cn.zbzs.liveassistant

import okhttp3.OkHttpClient
import okhttp3.Request
import java.time.OffsetDateTime

fun main() {
    val timestamp = "2026-11-29T08:00:00Z"
    fun localTime(value: String) = runCatching { OffsetDateTime.parse(value).toLocalTime().toString() }.getOrNull()
    val received = RoomSourceCheckSnapshot("room-id", timestamp, 10, "online", "received",
        SourceCheckObservation(timestamp, timestamp, true))
    fun render(snapshot: RoomSourceCheckSnapshot) = sourceCheckLines("room-id", snapshot, ::localTime)

    val fresh = checkNotNull(render(received))
    check(fresh.any { "已收到弹幕" in it })
    check(fresh.any { "已核实为本次检查期间的新评论" in it })
    check(fresh.any { "08:00" in it && "服务端接收" in it })
    val stale = checkNotNull(render(received.copy(status = "unverified_comment",
        observation = SourceCheckObservation(timestamp, null, false))))
    check(stale.any { "尚未通过" in it } && stale.none { "来源事件时间" in it })
    val noComment = checkNotNull(render(received.copy(status = "no_comment", observation = null)))
    check(noComment.any { "未收到弹幕" in it } && noComment.none { "已收到弹幕" in it })
    val fixture = checkNotNull(render(received.copy(probe = "fixture", status = "not_checked", observation = null)))
    check(fixture.any { "本地联调" in it } && fixture.none { "已核对抖音" in it })

    check(render(received.copy(roomId = "another-room")) == null)
    check(render(received.copy(asOf = "private-error")) == null)
    check(render(received.copy(windowSeconds = 300)) == null)
    check(render(received.copy(status = "private-error")) == null)
    check(render(received.copy(observation = null)) == null)
    check(render(received.copy(observation = SourceCheckObservation(timestamp, timestamp, false))) == null)
    check(render(received.copy(status = "connection_closed")) == null)
    check(render(received.copy(observation = SourceCheckObservation(timestamp, null, true))) == null)
    check(render(received.copy(probe = "offline")) == null)
    check("未获准" in sourceCheckFailureMessage(403))
    check("稍后" in sourceCheckFailureMessage(429))
    check("服务" in sourceCheckFailureMessage(404) && sourceCheckFailureMessage(404) == sourceCheckFailureMessage(405))

    val client = OkHttpClient()
    val request = Request.Builder().url("http://127.0.0.1/source-check").build()
    val pending = RoomSourceCheckCancellation(client)
    check(pending.canSend())
    val current = pending.newCall(request)
    check(!current.isCanceled())
    pending.cancel()
    check(!pending.canSend() && current.isCanceled())
    check(pending.newCall(request).isCanceled()) // Closing may race with a new authenticated call's creation.
    pending.cancel()

    val queued = RoomSourceCheckCancellation(client)
    queued.cancel()
    check(!queued.canSend() && queued.newCall(request).isCanceled())
    check(!client.newCall(request).isCanceled()) // A shared auth refresh is outside the cancelled factory.
    println("Room source check checks passed.")
}
