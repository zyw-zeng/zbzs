package cn.zbzs.liveassistant

import java.time.Instant

internal data class LivePlaybackSnapshot(
    val asOf: Instant,
    val available: Boolean,
    val pendingTasks: Int,
    val taskKind: String,
    val taskStatus: String,
    val receiptStatus: String,
    val receiptAt: String,
)

internal data class LivePlaybackText(val current: String, val waiting: String? = null, val asOf: Instant? = null)

internal const val SCENE_SNAPSHOT_MAX_AGE_MS = 5_000L

internal fun livePlaybackText(
    snapshot: LivePlaybackSnapshot?, mode: String, phase: String, online: Boolean, armed: Boolean,
    requestAgeMs: Long?, sceneStatusCurrent: Boolean = true,
): LivePlaybackText {
    if (!sceneStatusCurrent) return LivePlaybackText(
        if (mode == "shadow") "影子观察不送音" else "播报状态暂不可确认")
    val inactive = when (phase) {
        "active" -> null
        "ready" -> "等待开场"
        "starting" -> if (mode == "attended" && !armed) "开场确认中 · 本机未启用送音" else "开场确认中"
        "paused" -> "场次已暂停"
        "stopping" -> "场次正在结束"
        "ended" -> "场次已结束"
        "interrupted" -> "场次已中断"
        "failed" -> "场次启动失败"
        else -> "尚未创建场次"
    }
    if (inactive != null) return LivePlaybackText(inactive)
    if (mode == "shadow") return LivePlaybackText("影子观察不送音")
    if (mode != "attended") return LivePlaybackText("场次播报模式未确认")
    if (!online) return LivePlaybackText("设备通道未连接")
    if (!armed) return LivePlaybackText("本机未启用送音")
    if (snapshot == null || !snapshot.available || requestAgeMs == null || requestAgeMs !in 0L..SCENE_SNAPSHOT_MAX_AGE_MS) {
        return LivePlaybackText("播报状态暂不可确认")
    }

    val kind = when (snapshot.taskKind) {
        "reply" -> "互动回复"
        "narration" -> "空闲讲解"
        else -> "语音任务"
    }
    val current = when (snapshot.taskStatus) {
        "dispatched" -> "$kind · 已下发给设备"
        "accepted" -> "$kind · 设备已接单"
        "playing" -> "$kind · 设备已上报送音中"
        "" -> "暂无播报"
        else -> "播报阶段待确认"
    }
    return LivePlaybackText(current, "待播 ${snapshot.pendingTasks} 条", snapshot.asOf)
}

internal fun deviceReceiptLabel(status: String): String? = when (status) {
    "accepted" -> "已接单"
    "playing" -> "已开始送音"
    "completed" -> "已完成送音"
    "stopped" -> "已停止送音"
    "failed" -> "送音失败"
    "expired" -> "任务已过期"
    else -> null
}
