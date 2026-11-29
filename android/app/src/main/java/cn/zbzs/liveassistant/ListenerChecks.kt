package cn.zbzs.liveassistant

internal data class ListenerObservation(val result: String, val observedAt: String, val delayMs: Int?)

internal data class ListenerTerminalReceipt(val status: String, val receivedAt: String, val errorCode: String)

internal data class ListenerTaskSnapshot(val taskId: String, val kind: String, val status: String,
                                         val dispatchedAt: String, val deviceCompletedAt: String,
                                         val latestCheck: ListenerObservation?, val checkCount: Int,
                                         val deviceTerminalReceipt: ListenerTerminalReceipt? = null)

internal data class ListenerTaskText(val taskId: String, val heading: String, val lines: List<String>)

private fun terminalReceiptText(receipt: ListenerTerminalReceipt, localTime: (String) -> String?): String? {
    val at = localTime(receipt.receivedAt) ?: return null
    val status = when (receipt.status) {
        "completed" -> "已完成送音"
        "stopped" -> "已停止送音"
        "failed" -> "送音失败"
        "expired" -> "任务已过期"
        else -> return null
    }
    val reason = when (receipt.status to receipt.errorCode) {
        "stopped" to "stopped" -> "设备中止任务"
        "stopped" to "locally_disarmed" -> "设备未启用送音"
        "stopped" to "already_started" -> "设备此前已启动过该任务"
        "stopped" to "audio_focus_lost" -> "系统音频焦点中断"
        "stopped" to "audio_focus_unavailable" -> "未取得系统音频焦点"
        "failed" to "device_busy" -> "设备正在处理其他播报"
        "failed" to "media_or_usb_error" -> "音频读取或 USB 输出异常"
        "expired" to "expired" -> "超过可送音期限"
        else -> null
    }
    return listOfNotNull("设备终态回执", status, at, reason).joinToString(" · ")
}

internal fun listenerTaskText(task: ListenerTaskSnapshot, localTime: (String) -> String?): ListenerTaskText? {
    val id = diagnosticId(task.taskId) ?: return null
    val kind = when (task.kind) {
        "reply" -> "回复"
        "narration" -> "讲解"
        else -> return null
    }
    val status = when (task.status) {
        "queued" -> "等待合成"
        "generating" -> "合成中"
        "ready" -> "音频就绪"
        "dispatched" -> "已发给设备"
        "accepted" -> "设备已接单"
        "playing" -> "设备送音中"
        "completed" -> "已完成"
        "expired" -> "已过期"
        "stopped" -> "已停止"
        "failed" -> "失败"
        else -> "未知"
    }
    val receipt = task.deviceTerminalReceipt?.let { terminalReceiptText(it, localTime) }
        ?: localTime(task.deviceCompletedAt)?.let { "设备完成回执 · $it" }
        ?: "设备终态回执 · 暂无记录"
    val observation = task.latestCheck
    val heard = when (observation?.result) {
        null -> "暂无人工听音记录"
        "audible" -> "听到"
        "partial" -> "听到部分语音"
        "not_audible" -> "未听到"
        else -> "记录结果无法确认"
    }
    val observedAt = observation?.observedAt?.let(localTime)
    val delay = observation?.takeIf { it.result == "audible" || it.result == "partial" }
        ?.delayMs?.takeIf { it >= 0 }
    return ListenerTaskText(id, "$kind · 任务状态 $status", buildList {
        localTime(task.dispatchedAt)?.let { add("任务下发 · $it") }
        add(receipt)
        add(listOfNotNull("观众听音 · $heard", observedAt?.let { "观测时间 $it" }, delay?.let { "人工记录延迟 $it ms" })
            .joinToString(" · "))
        if (task.checkCount > 0) add("人工听音记录 ${task.checkCount} 次")
    })
}

internal fun listenerCheckReadError(status: Int?, code: String): String = when {
    status == 401 -> "登录已失效，请重新登录。"
    status == 403 -> "当前账号无权查看此场次的听音记录。"
    status == 404 && code == "listener_task_not_found" -> "未找到本场次内已派发的该任务。"
    status == 404 && code == "session_not_found" -> "此场次已不可用。"
    status == 405 || status == 404 && code == "http_error" -> "当前服务暂未提供观众端听音记录。"
    else -> "暂时无法读取观众端听音记录，请重试。"
}
