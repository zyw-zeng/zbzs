package cn.zbzs.liveassistant

import java.time.Instant

fun main() {
    val scope = Any()
    val scene = Any()
    val request = SceneStatusPoll(scope, scene, visit = 2L, viewEpoch = 3, version = 7L)
    check(request.matches(scope, scene, 2L, 3, 7L))
    check(!request.matches(Any(), scene, 2L, 3, 7L))
    check(!request.matches(scope, Any(), 2L, 3, 7L))
    check(!request.matches(scope, scene, null, 3, 7L))
    check(!request.matches(scope, scene, 4L, 3, 7L))
    check(!request.matches(scope, scene, 2L, 4, 7L))
    check(!request.matches(scope, scene, 2L, 3, 8L)) // A control may fail to return a new scene even after changing the server state.
    check(request.canSend(scope, 2L, 3, 7L))
    check(!request.canSend(scope, 2L, 3, 8L))
    check(!request.canSend(scope, null, 3, 7L) && !request.canSend(scope, 2L, 4, 7L))

    val now = Instant.parse("2026-11-30T06:00:00Z")
    fun CurrentSceneStatus.text(elapsed: Long) = display("正在助播", elapsed, Instant::toString)

    val pending = CurrentSceneStatus()
    check(pending.text(1_000L) == "正在核对场次状态")
    check(pending.failed().text(1_000L) == "场次状态暂无法核对")

    val quietShadow = CurrentSceneStatus(confirmedAt = now, requestedAt = 1_000L)
    check(quietShadow.text(2_800L) == "正在助播")
    check(quietShadow.text(6_000L) == "正在助播")
    val lastConfirmed = "\n上次确认  正在助播 · $now"
    check(quietShadow.text(6_001L) == "正在核对场次状态$lastConfirmed")
    check(quietShadow.awaitingRead().text(3_000L) == "正在核对场次状态$lastConfirmed")
    val failedShadow = quietShadow.failed()
    check(failedShadow.text(2_800L) == "场次状态暂无法核对$lastConfirmed")
    check(CurrentSceneStatus(now.plusSeconds(2), 3_000L).text(3_200L) == "正在助播")

    println("Current scene status checks passed")
}
