package cn.zbzs.liveassistant

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.media.AudioDeviceCallback
import android.os.Handler
import android.os.IBinder
import android.os.Looper
import android.os.SystemClock
import okhttp3.Call
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import okio.ByteString.Companion.toByteString
import org.json.JSONObject
import java.io.IOException
import java.time.Instant
import java.util.UUID
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicInteger
import java.util.concurrent.atomic.AtomicLong

internal data class PlaybackCancellation(val revoke: Boolean, val acknowledgeStop: Boolean)

internal fun playbackCancellation(
    currentSession: String?, currentGeneration: Long?,
    eventSession: String?, eventGeneration: Long?, eventLease: String?, status: String
): PlaybackCancellation {
    val targetsLease = currentSession != null && currentGeneration != null &&
        eventSession == currentSession && eventGeneration != null && eventGeneration >= currentGeneration
    // The server sends an idle snapshot when the previous scene has already ended.
    val idle = status == "idle" && eventSession == null && eventGeneration == null && eventLease == null
    val acknowledgeStop = status == "stopping" && !eventSession.isNullOrEmpty() &&
        eventGeneration != null && eventGeneration >= 0 && (currentSession == null || targetsLease)
    return PlaybackCancellation(idle || targetsLease, acknowledgeStop)
}

internal fun playbackStopScene(
    frame: PlaybackSceneFrame?, lastFrame: PlaybackSceneFrame?, leased: PlaybackScene?, approved: PlaybackScene?,
    nullLease: Boolean, remainingMs: Any?,
): PlaybackScene? {
    val target = frame?.scene ?: return null
    if (frame.status != "stopping" || target.id.isEmpty() || target.generation < 0 || !nullLease ||
        remainingMs != 0 && remainingMs != 0L) return null
    if (listOfNotNull(leased, approved).any { it.id != target.id || it.generation > target.generation }) return null
    val last = lastFrame?.scene
    if (last != null) {
        val ended = lastFrame.status in terminalSceneStates
        if (last.id == target.id && (ended || last.generation > target.generation) || last.id != target.id && !ended) return null
    }
    return target
}

internal class PlaybackStopAcknowledgements {
    private var last: PlaybackScene? = null

    fun acknowledge(scene: PlaybackScene, stop: () -> Unit, send: (PlaybackScene) -> Boolean) {
        stop()
        if (last != scene && send(scene)) last = scene
    }

    fun reset() {
        last = null
    }
}

internal class PlaybackDeliverySlot<T : Any> {
    var current: T? = null

    fun finish(delivery: T, acknowledge: () -> Unit) {
        if (current !== delivery) return
        // A terminal ACK permits the server to dispatch the next task immediately.
        current = null
        acknowledge()
    }
}

internal object PlaybackStatus {
    @Volatile var description = "设备通道未启动"
    @Volatile var currentTaskKind = ""
    @Volatile var currentTaskStatus = ""
    @Volatile var lastTaskSummary = "尚无弹幕或话术播报"
    @Volatile var connected = false
    @Volatile var running = false
    @Volatile var sceneApproval: ApprovedScenePlayback? = null
    val stopVersion = AtomicInteger()
    val connectionVersion = AtomicLong()

    val armed: Boolean get() = sceneApproval?.let { matchesApproval(it.confirmation) } == true

    fun allowsPlayback(scene: PlaybackScene): Boolean =
        sceneApproval?.allows(scene, stopVersion.get(), connectionVersion.get()) == true

    fun captureApproval(attended: Boolean): SceneActivationApproval =
        SceneActivationApproval(stopVersion.get(), if (attended) connectionVersion.get() else null)

    fun matchesApproval(approval: SceneActivationApproval): Boolean = approval.matches(stopVersion.get(), connectionVersion.get())
}

internal class PlaybackService : Service() {
    private val main = Handler(Looper.getMainLooper())
    private val work = Executors.newSingleThreadExecutor()
    private val setup = Executors.newSingleThreadExecutor()
    private lateinit var audio: UsbAudio
    private var observer: AudioDeviceCallback? = null

    private var device = ""
    private var deviceScope: LoginScope? = null
    private var lastStartId = 0
    @Volatile private var credential: DeviceCredential? = null
    private var renewAt = Long.MAX_VALUE
    private var renewal: DeviceCredential? = null
    private var renewalFetching = false
    @Volatile private var socket: WebSocket? = null
    @Volatile private var lease: Lease? = null
    private val deliveries = PlaybackDeliverySlot<Delivery>()
    @Volatile private var mediaCall: Call? = null
    @Volatile private var lastServerSignal = 0L
    private var connecting = false
    private var lastSequence: Long? = null
    private var lastSceneFrame: PlaybackSceneFrame? = null
    private val stopAcknowledgements = PlaybackStopAcknowledgements()
    private var lastFinished = "尚无送音记录"
    private var lastReceiptStatus = ""
    private var lastReceiptAt = ""
    private var noticeIssue: PlaybackNotice? = null
    private var lastNotice: PlaybackNotice? = null
    private var noticeUsbReady = false
    private val notificationManager by lazy { getSystemService(NotificationManager::class.java) }
    private val websocketClient by lazy { AppState.api.client.newBuilder().pingInterval(5, TimeUnit.SECONDS).build() }

    private val heartbeat = object : Runnable {
        override fun run() {
            val scope = deviceScope ?: return
            if (runningService !== this@PlaybackService) return
            if (!AppState.api.isCurrent(scope)) {
                closeScopedChannel("登录已更新，设备通道已关闭", PLAYBACK_LOGIN_CHECK)
                return
            }
            val current = socket
            val now = SystemClock.elapsedRealtime()
            when {
                scope.installationRevoked -> {
                    stopRevokedInstallation()
                    return
                }
                current == null -> connect()
                !credentialIsCurrent() -> disconnected("登录已更新，设备通道已关闭", PLAYBACK_LOGIN_CHECK)
                deviceHeartbeatExpired(lastServerSignal, now) -> disconnected("设备通道超时")
                PlaybackStatus.connected -> {
                    expirePlaybackLease(now)
                    current.send(routeMessage("heartbeat").toString())
                    if (now >= renewAt && !renewalFetching) requestRenewal(current)
                }
            }
            updateNotification()
            main.postDelayed(this, 2000)
        }
    }

    override fun onCreate() {
        super.onCreate()
        AppState.initialize(this)
        audio = UsbAudio(this)
        notificationManager.createNotificationChannel(
            NotificationChannel(PLAYBACK_NOTIFICATION_CHANNEL, "直播送音", NotificationManager.IMPORTANCE_LOW))
        observer = audio.observe {
            if (runningService !== this) return@observe
            if (PlaybackStatus.armed && !VerifiedRoute.matches(audio.route())) {
                stopAudio("USB 音频路由已更换")
                noticeIssue = PLAYBACK_USB_CHECK
            }
            socket?.takeIf { PlaybackStatus.connected }?.send(routeMessage("route_status").toString())
            updateNotification()
        }
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        lastStartId = startId
        if (intent?.action == ACTION_STOP) {
            val hadActiveService = runningService === this
            stop()
            if (!hadActiveService) stopSelf(startId)
            return START_NOT_STICKY
        }
        val requested = startup.take(intent?.getStringExtra(EXTRA_START_TICKET),
            AppState.api.loginScope?.takeUnless { it.installationRevoked }, PlaybackStatus.stopVersion.get())
        if (requested == null) {
            if (runningService !== this) {
                if (deviceScope == null) {
                    // Meet Android's foreground deadline without opening a channel.
                    startForeground(NOTIFICATION_ID, notification(PLAYBACK_STOP_REVIEW))
                }
                // A later start ID may still be waiting for its callback.
                stopSelf(startId)
            }
            return START_NOT_STICKY
        }
        VerifiedRoute.cancelPending()
        if (deviceScope != null && (device != requested.deviceId || deviceScope !== requested.scope)) {
            disconnected("已切换安装实例", null)
        }
        device = requested.deviceId
        deviceScope = requested.scope
        val content = notificationContent()
        startForeground(NOTIFICATION_ID, notification(content))
        lastNotice = content
        PlaybackStatus.running = true
        runningService = this
        if (!PlaybackStatus.connected) PlaybackStatus.description = "正在连接设备通道"
        main.removeCallbacks(heartbeat)
        main.post(heartbeat)
        return START_NOT_STICKY
    }

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onDestroy() {
        if (runningService === this) runningService = null
        main.removeCallbacks(heartbeat)
        deviceScope?.let { scope ->
            disconnected(if (scope.installationRevoked) INSTALLATION_REVOKED_MESSAGE else "设备通道已关闭")
            PlaybackStatus.running = false
        }
        observer?.let(audio::forget)
        setup.shutdownNow()
        work.shutdownNow()
        super.onDestroy()
    }

    private fun connect() {
        if (!PlaybackStatus.running || device.isEmpty() || connecting || socket != null) return
        val scope = deviceScope ?: return
        connecting = true
        val attempt = PlaybackStatus.connectionVersion.incrementAndGet()
        val deviceId = device
        setup.execute {
            val result = runCatching { AppState.api.deviceCredential(deviceId, scope) }
            main.post {
                if (runningService !== this || attempt != PlaybackStatus.connectionVersion.get() ||
                    !AppState.api.isCurrent(scope)) return@post
                connecting = false
                if (scope.installationRevoked) {
                    stopRevokedInstallation()
                    return@post
                }
                result.onSuccess { credential ->
                    if (!AppState.api.isCurrent(credential.scope)) return@onSuccess
                    acceptCredential(credential)
                    val request = Request.Builder().url(AppState.api.url(credential.scope, "devices/stream"))
                        .header("Authorization", "Bearer ${credential.token}").build()
                    lastServerSignal = SystemClock.elapsedRealtime()
                    socket = websocketClient.newWebSocket(request, object : WebSocketListener() {
                        override fun onOpen(webSocket: WebSocket, response: Response) {
                            val receivedAt = SystemClock.elapsedRealtime()
                            main.post {
                                if (ownsSocket(webSocket) && AppState.api.isCurrent(scope) && !scope.installationRevoked) {
                                    if (deviceHeartbeatExpired(receivedAt, SystemClock.elapsedRealtime())) {
                                        disconnected("设备通道回执超时")
                                        return@post
                                    }
                                    lastServerSignal = receivedAt
                                    webSocket.send(routeMessage("hello").toString())
                                }
                            }
                        }

                        override fun onMessage(webSocket: WebSocket, text: String) {
                            val receivedAt = SystemClock.elapsedRealtime()
                            main.post {
                                receive(webSocket, text, receivedAt)
                            }
                        }

                        override fun onClosing(webSocket: WebSocket, code: Int, reason: String) {
                            main.post {
                                if (ownsSocket(webSocket)) disconnected("服务端已关闭设备通道")
                            }
                        }

                        override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
                            main.post {
                                if (ownsSocket(webSocket)) disconnected("设备通道连接失败")
                            }
                        }
                    })
                }.onFailure {
                    PlaybackStatus.description = "获取设备凭据失败，可返回登录后重试"
                    PlaybackStatus.sceneApproval = null
                    noticeIssue = PLAYBACK_LOGIN_CHECK
                    updateNotification()
                }
            }
        }
    }

    private fun ownsSocket(current: WebSocket) = runningService === this && socket === current

    private fun requestRenewal(current: WebSocket) {
        val scope = credential?.scope ?: return
        renewalFetching = true
        renewal = null
        val deviceId = device
        setup.execute {
            val result = runCatching { AppState.api.deviceCredential(deviceId, scope) }
            main.post {
                if (!ownsSocket(current) || !AppState.api.isCurrent(scope)) return@post
                renewalFetching = false
                if (scope.installationRevoked) {
                    stopRevokedInstallation()
                    return@post
                }
                renewAt = SystemClock.elapsedRealtime() + 5000
                result.onSuccess { credential ->
                    if (!AppState.api.isCurrent(credential.scope)) return@onSuccess
                    renewal = credential
                    current.send(json("v" to 1, "type" to "renew", "payload" to
                        json("device_token" to credential.token)).toString())
                }
            }
        }
    }

    private fun acceptCredential(credential: DeviceCredential) {
        val ttl = minOf(credential.expiresIn, 86400) * 1000
        this.credential = credential
        renewAt = SystemClock.elapsedRealtime() + ttl - minOf(60_000, maxOf(1000, ttl / 3))
        renewal = null
    }

    private fun routeMessage(type: String, usbReadyOverride: Boolean? = null, routeOverride: String? = null): JSONObject {
        val route = audio.route()
        val usbReady = usbReadyOverride ?: VerifiedRoute.matches(route)
        noticeUsbReady = usbReady
        val routeLabel = (routeOverride ?: route.label).take(100).takeUnless { it.contains('\u0000') }.orEmpty()
        return json("v" to 1, "type" to type, "payload" to json(
            "usb_ready" to usbReady,
            "route" to routeLabel.ifEmpty { "USB 未连接" },
            "device_version" to BuildConfig.VERSION_NAME,
            "last_seq" to (lastSequence ?: 0L),
            "last_receipt_status" to lastReceiptStatus,
            "last_receipt_at" to lastReceiptAt,
        ))
    }

    private fun sceneFrame(event: JSONObject, status: String): PlaybackSceneFrame? {
        if (status == "idle") {
            return if (event.opt("session_id") === JSONObject.NULL && event.opt("generation") === JSONObject.NULL &&
                event.opt("lease_id") === JSONObject.NULL) PlaybackSceneFrame(null, status) else null
        }
        val id = event.text("session_id")
        val generation = event.optLong("generation", -1)
        if (id.isEmpty() || generation < 0 || status.isEmpty()) return null
        return PlaybackSceneFrame(PlaybackScene(id, generation), status)
    }

    private fun observeSceneFrame(frame: PlaybackSceneFrame): Boolean {
        val previous = lastSceneFrame?.scene
        val candidate = frame.scene
        if (candidate != null && previous?.id == candidate.id && candidate.generation < previous.generation) return false
        lastSceneFrame = if (frame.idle) {
            // Keep the last scene identity so a late REST response can't arm an already departed scene.
            previous?.let { PlaybackSceneFrame(it, "ended") }
        } else frame
        val approved = PlaybackStatus.sceneApproval ?: return false
        val current = approved.afterFrame(frame)
        PlaybackStatus.sceneApproval = current
        return current == null
    }

    private fun receive(channel: WebSocket, text: String, receivedAt: Long) {
        if (!ownsSocket(channel)) return
        if (!credentialIsCurrent()) {
            disconnected("登录已更新，设备通道已关闭", PLAYBACK_LOGIN_CHECK)
            return
        }
        if (text.length > 16000) return
        val event = runCatching { JSONObject(text) }.getOrNull() ?: return
        if (event.optInt("v") != 1) return
        when (val type = event.text("type")) {
            "renewed" -> renewal?.let(::acceptCredential)
            "sync", "lease", "heartbeat_ack" -> {
                val payload = event.optJSONObject("payload") ?: return
                val time = parseTime(payload.text("server_time")) ?: return
                val now = SystemClock.elapsedRealtime()
                if (deviceHeartbeatExpired(receivedAt, now)) {
                    disconnected("设备通道回执超时")
                    return
                }
                expirePlaybackLease(receivedAt)
                lastServerSignal = receivedAt
                PlaybackStatus.connected = true
                val leaseId = event.text("lease_id")
                val sessionId = event.text("session_id")
                val generation = event.optLong("generation", -1)
                val remaining = payload.optLong("remaining_ms", 0L)
                val hasLease = leaseId.isNotEmpty() && sessionId.isNotEmpty() && generation >= 0 && remaining > DEVICE_LEASE_CLOCK_MARGIN_MS
                val frame = if (type == "sync") sceneFrame(event, payload.text("status"))
                    else if (hasLease) PlaybackSceneFrame(PlaybackScene(sessionId, generation), "active") else null
                val previous = lease
                val stopScene = if (type == "sync") playbackStopScene(
                    frame, lastSceneFrame, (previous ?: deliveries.current?.lease)?.scene, PlaybackStatus.sceneApproval?.scene,
                    event.opt("lease_id") === JSONObject.NULL, payload.opt("remaining_ms"),
                ) else null
                val revokeApproval = frame?.let(::observeSceneFrame) == true
                if (type == "sync") {
                    lastSequence = payload.optLong("last_seq", 0)
                    val notice = playbackSceneNotice(payload.text("status"), payload.text("status_reason_code"))
                    if (notice == null || !PlaybackStatus.armed) noticeIssue = notice
                }
                if (stopScene != null) {
                    acknowledgeStop(channel, stopScene, revokeApproval)
                } else if (!hasLease) {
                    if (revokeApproval || previous != null || deliveries.current != null) {
                        stopLeaseAudio("播放权限已撤销", revokeApproval)
                    }
                    lease = null
                } else {
                    if (revokeApproval || previous != null && (previous.id != leaseId || previous.generation != generation ||
                            previous.session != sessionId)) {
                        stopLeaseAudio("播放代次已切换", revokeApproval)
                    }
                    lease = Lease(leaseId, sessionId, generation, deviceLeaseDeadline(receivedAt, remaining), time, receivedAt)
                    expirePlaybackLease(now)
                }
                PlaybackStatus.description = if (PlaybackStatus.armed) "设备通道已连接 · $lastFinished"
                    else "设备通道已连接 · 等待手动开始或恢复"
                updateNotification()
            }
            "cancel" -> {
                val currentLease = lease
                val eventSession = event.text("session_id").takeUnless { event.opt("session_id") === JSONObject.NULL }
                val generation = event.optLong("generation", -1).takeUnless { event.opt("generation") === JSONObject.NULL }
                val eventLease = event.text("lease_id").takeUnless { event.opt("lease_id") === JSONObject.NULL }
                val payload = event.optJSONObject("payload")
                val status = payload?.text("status").orEmpty()
                val cancellation = playbackCancellation(currentLease?.session, currentLease?.generation,
                    eventSession, generation, eventLease, status)
                val frame = sceneFrame(event, status)
                val target = PlaybackStatus.sceneApproval
                val stopScene = if (cancellation.acknowledgeStop) playbackStopScene(
                    frame, lastSceneFrame, (currentLease ?: deliveries.current?.lease)?.scene, target?.scene,
                    event.opt("lease_id") === JSONObject.NULL, payload?.opt("remaining_ms"),
                ) else null
                val approvalTargeted = frame != null && (frame.idle || frame.scene?.id == target?.scene?.id)
                val revokeApproval = if (frame != null && (cancellation.revoke || approvalTargeted || stopScene != null)) {
                    observeSceneFrame(frame)
                } else false
                if (!cancellation.revoke && stopScene == null && !revokeApproval) return
                payload?.let {
                    lastServerSignal = maxOf(lastServerSignal, receivedAt)
                    lastSequence = it.optLong("last_seq", lastSequence ?: 0)
                }
                if (stopScene != null) {
                    acknowledgeStop(channel, stopScene, revokeApproval)
                } else if (cancellation.revoke || revokeApproval) {
                    stopLeaseAudio("服务端已取消送音", revokeApproval)
                    lease = null
                }
                if (!PlaybackStatus.armed) {
                    noticeIssue = payload?.let { playbackSceneNotice(status, it.text("status_reason_code")) }
                        ?: PLAYBACK_STOP_REVIEW
                }
                updateNotification()
            }
            "play" -> startDelivery(event)
        }
    }

    private fun acknowledgeStop(channel: WebSocket, scene: PlaybackScene, revokeApproval: Boolean) {
        if (!ownsSocket(channel) || !credentialIsCurrent()) return
        stopAcknowledgements.acknowledge(scene, stop = {
            stopLeaseAudio("服务端已取消送音", revokeApproval)
            lease = null
        }, send = {
            channel.send(json("v" to 1, "type" to "stop_ack", "session_id" to it.id, "generation" to it.generation).toString())
        })
    }

    private fun startDelivery(event: JSONObject) {
        val channel = socket ?: return
        val currentLease = lease ?: return
        val task = event.text("task_id")
        val session = event.text("session_id")
        val generation = event.optLong("generation", -1)
        val payload = event.optJSONObject("payload") ?: return
        val taskKind = payload.text("kind").ifEmpty { "reply" }
        val expiry = parseTime(event.text("expires_at")) ?: return
        val sequence = event.optLong("seq", -1)
        if (task.isEmpty() || session != currentLease.session ||
            generation != currentLease.generation || event.text("lease_id") != currentLease.id ||
            sequence < 0 || SystemClock.elapsedRealtime() >= currentLease.deadline) return
        val prior = lastSequence
        if (prior != null && sequence <= prior) return
        if (prior != null && sequence != prior + 1) {
            disconnected("任务顺序中断，设备需要重新同步后恢复")
            return
        }
        lastSequence = sequence
        val job = Delivery(task, currentLease, currentLease.elapsedAt + (expiry - currentLease.serverAt) - DEVICE_LEASE_CLOCK_MARGIN_MS, channel)
        if (job.deadline <= SystemClock.elapsedRealtime()) {
            acknowledge(job, "expired", "expired")
            return
        }
        if (!PlaybackStatus.allowsPlayback(currentLease.scene)) {
            acknowledge(job, "stopped", "locally_disarmed")
            return
        }
        if (deliveries.current != null) {
            acknowledge(job, "failed", "device_busy")
            return
        }
        if (hasStarted(job.taskId)) {
            acknowledge(job, "stopped", "already_started")
            return
        }
        deliveries.current = job
        PlaybackStatus.currentTaskKind = taskKind
        PlaybackStatus.currentTaskStatus = "accepted"
        PlaybackStatus.lastTaskSummary = if (taskKind == "narration") "商品话术已接收，准备播报" else "弹幕回复已接收，准备播报"
        acknowledge(job, "accepted")
        updateNotification()
        work.execute {
            try {
                val pcm = loadAudio(job, payload)
                if (!valid(job)) throw IOException("播放授权已过期")
                val route = audio.route()
                val output = route.output ?: throw IOException("未发现 USB 音频输出")
                val proof = VerifiedRoute.verification(route) ?: throw IOException("USB 回送待验证")
                try {
                    audio.playOn(output, pcm, { valid(job) && VerifiedRoute.isCurrent(proof) }, {
                        if (!rememberStarted(job.taskId)) throw IOException("无法保存播放状态")
                    }, onFocusInterrupted = { interruption ->
                        finishFocusInterruption(job, interruption)
                    }) {
                        acknowledge(job, "playing")
                    }
                } catch (error: UsbOutputRouteException) {
                    finishUsbRouteFailure(job, proof, error.failure)
                    return@execute
                }
                finishDelivery(job, "completed", "上条播放已送达本机 USB")
            } catch (error: Exception) {
                if (error is UsbAudioFocusException) {
                    finishFocusInterruption(job, error.interruption)
                    return@execute
                }
                val expired = SystemClock.elapsedRealtime() >= job.deadline
                val reason = when {
                    job.stopped -> "stopped"
                    expired -> "expired"
                    else -> "failed"
                }
                val description = when (reason) {
                    "stopped" -> "上条播放已停止"
                    "expired" -> "上条播放已过期"
                    else -> error.message ?: "上条播放失败"
                }
                finishDelivery(job, reason, description, if (reason == "failed") "media_or_usb_error" else reason)
            }
        }
    }

    private fun finishUsbRouteFailure(job: Delivery, proof: UsbLoopbackVerification.Attempt, failure: UsbOutputRouteFailure) {
        main.post {
            deliveries.finish(job) {
                val current = lease
                if (!ownsSocket(job.socket) || job.stopped || current == null || current.id != job.lease.id ||
                    current.scene != job.lease.scene || !PlaybackStatus.connected ||
                    !PlaybackStatus.allowsPlayback(job.lease.scene) || AppState.api.installationRevoked ||
                    !credentialIsCurrent()) return@finish
                if (!VerifiedRoute.invalidate(proof)) {
                    acknowledge(job, "failed", "media_or_usb_error")
                    return@finish
                }
                job.stopped = true
                PlaybackStatus.stopVersion.incrementAndGet()
                lastFinished = failure.message
                stopAudio(failure.message)
                noticeIssue = PLAYBACK_USB_CHECK
                acknowledge(job, "failed", "media_or_usb_error")
                job.socket.send(routeMessage("route_status").toString())
                updateNotification()
            }
        }
    }

    private fun finishFocusInterruption(job: Delivery, interruption: UsbAudioFocusInterruption) {
        if (Looper.myLooper() != main.looper) {
            main.post { finishFocusInterruption(job, interruption) }
            return
        }
        deliveries.finish(job) {
            val current = lease
            if (socket !== job.socket || current == null || current.id != job.lease.id || current.scene != job.lease.scene ||
                !PlaybackStatus.connected || !PlaybackStatus.allowsPlayback(job.lease.scene) ||
                AppState.api.installationRevoked || !credentialIsCurrent()) return@finish
            job.stopped = true
            PlaybackStatus.stopVersion.incrementAndGet()
            lastFinished = interruption.message
            stopAudio(interruption.message)
            val title = if (interruption == UsbAudioFocusInterruption.UNAVAILABLE) "系统音频暂不可用 · 已停声" else "系统音频中断 · 已停声"
            noticeIssue = PlaybackNotice(title, CHECK_AUDIO_FOCUS)
            acknowledge(job, "stopped", interruption.code)
            updateNotification()
        }
    }

    private fun finishDelivery(job: Delivery, status: String, description: String, code: String? = null) {
        main.post {
            deliveries.finish(job) {
                if (socket !== job.socket) return@finish
                lastFinished = description
                PlaybackStatus.currentTaskStatus = status
                PlaybackStatus.lastTaskSummary = description
                acknowledge(job, status, code)
                if (PlaybackStatus.connected && PlaybackStatus.armed) {
                    PlaybackStatus.description = "设备通道已连接 · $lastFinished"
                }
            }
        }
    }

    private fun loadAudio(job: Delivery, payload: JSONObject): Pcm {
        val mediaId = payload.text("media_id")
        val hash = payload.text("sha256")
        val size = payload.optLong("size_bytes", -1)
        val duration = payload.optLong("duration_ms", -1)
        if (mediaId.isEmpty() || size !in 44L..4_000_000L || hash.length != 64 ||
            duration !in 1..30_000 || payload.text("content_type") != "audio/wav"
        ) throw IOException("服务器音频描述不完整")
        val issued = credential ?: throw IOException("设备登录已失效")
        val url = AppState.api.url(issued.scope, "devices/media").newBuilder().addPathSegment(mediaId)
            .addQueryParameter("task_id", job.taskId).build()
        val request = Request.Builder().url(url).header("Authorization", "Bearer ${issued.token}").build()
        val call = AppState.api.client.newCall(request)
        mediaCall = call
        try {
            if (!valid(job)) throw IOException("播放授权已过期")
            val bytes = call.execute().use { response ->
                if (!response.isSuccessful) throw IOException("语音下载失败（${response.code}）")
                val source = response.body?.source() ?: throw IOException("服务器未返回音频")
                if (source.request(size + 1)) throw IOException("服务器音频超出声明大小")
                source.readByteArray()
            }
            if (bytes.size.toLong() != size || bytes.toByteString().sha256().hex() != hash.lowercase()) {
                throw IOException("语音完整性校验失败")
            }
            val pcm = Pcm.fromWav(bytes)
            if (pcm.bytes.size.toLong() * 1000L / (pcm.sampleRate * pcm.channels * 2) > 30_000) {
                throw IOException("语音长度超出端侧播放上限")
            }
            return pcm.forUsb()
        } finally {
            mediaCall = null
        }
    }

    private fun valid(job: Delivery): Boolean {
        if (socket !== job.socket || AppState.api.installationRevoked) return false
        val current = lease ?: return false
        val now = SystemClock.elapsedRealtime()
        return PlaybackStatus.allowsPlayback(job.lease.scene) && PlaybackStatus.connected && !job.stopped &&
            current.id == job.lease.id && current.scene == job.lease.scene &&
            now - lastServerSignal < DEVICE_HEARTBEAT_TIMEOUT_MS &&
            now < current.deadline && now < job.deadline && credentialIsCurrent()
    }

    private fun credentialIsCurrent() = credential?.let { AppState.api.isCurrent(it.scope) } == true

    private fun acknowledge(job: Delivery, state: String, code: String? = null) {
        if (Looper.myLooper() != main.looper) {
            main.post { acknowledge(job, state, code) }
            return
        }
        if (socket !== job.socket || state == "playing" && job.stopped) return
        job.ack += 1
        lastReceiptStatus = state
        lastReceiptAt = Instant.now().toString()
        PlaybackStatus.currentTaskStatus = state
        if (state == "playing") {
            PlaybackStatus.lastTaskSummary = if (PlaybackStatus.currentTaskKind == "narration") "正在播报商品话术" else "正在播报弹幕回复"
        }
        job.socket.send(json("v" to 1, "type" to "playback_ack",
            "event_id" to UUID.randomUUID().toString(), "ack_seq" to job.ack,
            "session_id" to job.lease.session, "task_id" to job.taskId,
            "generation" to job.lease.generation, "lease_id" to job.lease.id,
            "payload" to json("status" to state).apply { code?.let { put("error_code", it) } }).toString())
    }

    private fun hasStarted(taskId: String): Boolean =
        getSharedPreferences("playback", Context.MODE_PRIVATE).contains(taskId)

    private fun rememberStarted(taskId: String): Boolean {
        val prefs = getSharedPreferences("playback", Context.MODE_PRIVATE)
        val now = System.currentTimeMillis()
        val editor = prefs.edit()
        prefs.all.forEach { (key, value) ->
            if (value is Long && value < now - 86400000L) editor.remove(key)
        }
        return editor.putLong(taskId, now).commit()
    }

    private fun stopLeaseAudio(reason: String, revokeApproval: Boolean) {
        val oldScene = (lease ?: deliveries.current?.lease)?.scene
        stopAudio(reason, clearApproval = revokeApproval || oldScene?.let(PlaybackStatus::allowsPlayback) == true)
        if (!PlaybackStatus.armed && noticeIssue == null) noticeIssue = PLAYBACK_STOP_REVIEW
    }

    private fun expirePlaybackLease(now: Long) {
        val current = lease ?: return
        if (now < current.deadline) return
        val authorized = PlaybackStatus.allowsPlayback(current.scene)
        stopAudio("播放租约已到期", clearApproval = authorized)
        if (!PlaybackStatus.armed) noticeIssue = PLAYBACK_LEASE_EXPIRED
    }

    private fun stopAudio(reason: String, clearApproval: Boolean = true) {
        if (clearApproval) PlaybackStatus.sceneApproval = null
        PlaybackStatus.description = reason
        deliveries.current?.stopped = true
        mediaCall?.cancel()
        audio.stop()
    }

    private fun disconnected(reason: String, notice: PlaybackNotice? = PLAYBACK_LINK_LOST) {
        PlaybackStatus.connectionVersion.incrementAndGet()
        stopAudio(reason)
        socket?.cancel()
        socket = null
        credential = null
        renewAt = Long.MAX_VALUE
        renewal = null
        renewalFetching = false
        lease = null
        lastServerSignal = 0
        lastSequence = null
        lastSceneFrame = null
        stopAcknowledgements.reset()
        connecting = false
        PlaybackStatus.connected = false
        noticeUsbReady = false
        noticeIssue = notice
        updateNotification()
    }

    private fun armCurrentConnection(requested: String, scene: PlaybackScene, approval: SceneActivationApproval) {
        if (approval.connectionVersion == null || !PlaybackStatus.connected || device != requested || socket == null ||
            !credentialIsCurrent() || AppState.api.installationRevoked || !PlaybackStatus.matchesApproval(approval) ||
            !VerifiedRoute.matches(audio.route())) return
        val pending = ApprovedScenePlayback(scene, approval)
        val previous = lastSceneFrame
        val authorized = if (previous == null) pending else pending.afterFrame(previous) ?: return
        PlaybackStatus.sceneApproval = authorized
        noticeUsbReady = true
        noticeIssue = null
        updateNotification()
    }

    private fun stopRevokedInstallation() {
        PlaybackStatus.stopVersion.incrementAndGet()
        closeScopedChannel(INSTALLATION_REVOKED_MESSAGE, PLAYBACK_LINK_LOST)
    }

    private fun closeScopedChannel(reason: String, notice: PlaybackNotice) {
        main.removeCallbacks(heartbeat)
        disconnected(reason, notice)
        runningService = null
        PlaybackStatus.running = false
        stopSelf(lastStartId)
    }

    private fun stopFromLocalRequest() {
        runningService = null
        main.removeCallbacks(heartbeat)
        stopAudio("已执行本机急停")
        lastReceiptStatus = "stopped"
        lastReceiptAt = Instant.now().toString()
        socket?.send(routeMessage("route_status", usbReadyOverride = false, routeOverride = "local_stop").toString())
        stopSelf()
    }

    private fun notificationContent(): PlaybackNotice {
        val connected = PlaybackStatus.connected
        val issued = credential
        val issue = if (AppState.api.loginScope == null || issued != null && !AppState.api.isCurrent(issued.scope)) {
            PLAYBACK_LOGIN_CHECK
        } else noticeIssue
        val leaseReady = lease?.let { PlaybackStatus.allowsPlayback(it.scene) && SystemClock.elapsedRealtime() < it.deadline } == true
        val base = playbackNotificationContent(connected, connected && noticeUsbReady, PlaybackStatus.armed, leaseReady, issue)
        if (issue != null) return base
        val kind = when (PlaybackStatus.currentTaskKind) {
            "narration" -> "商品话术"
            "reply" -> "弹幕回复"
            else -> "等待任务"
        }
        val status = when (PlaybackStatus.currentTaskStatus) {
            "accepted" -> "设备已接单"
            "playing" -> "正在播报"
            "completed" -> "已播报完成"
            "failed", "stopped", "expired" -> "本次任务已停止"
            else -> "持续运行中"
        }
        return PlaybackNotice("直播助手运行中 · $kind · $status",
            "${base.summary}。${PlaybackStatus.lastTaskSummary}")
    }

    private fun updateNotification() {
        if (runningService !== this) return
        val content = notificationContent()
        if (content == lastNotice) return
        notificationManager.notify(NOTIFICATION_ID, notification(content))
        lastNotice = content
    }

    private fun notification(content: PlaybackNotice): Notification {
        val launch = PendingIntent.getActivity(this, 0, Intent(this, MainActivity::class.java),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
        val stop = PendingIntent.getService(this, 1, Intent(this, PlaybackService::class.java).setAction(ACTION_STOP),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
        return Notification.Builder(this, PLAYBACK_NOTIFICATION_CHANNEL)
            .setSmallIcon(android.R.drawable.ic_media_play)
            .setContentTitle("直播助手")
            .setContentText(content.summary)
            .setStyle(Notification.BigTextStyle().bigText("${content.summary}\n${content.detail}"))
            .setContentIntent(launch)
            .setOngoing(true)
            .setOnlyAlertOnce(true)
            .addAction(Notification.Action.Builder(null, "本机急停", stop).build())
            .build()
    }

    private data class Lease(val id: String, val session: String, val generation: Long,
                             val deadline: Long, val serverAt: Long, val elapsedAt: Long) {
        val scene = PlaybackScene(session, generation)
    }
    private class Delivery(val taskId: String, val lease: Lease, val deadline: Long, val socket: WebSocket) {
        var ack = 0
        @Volatile var stopped = false
    }

    companion object {
        private const val ACTION_STOP = "cn.zbzs.liveassistant.LOCAL_STOP"
        private const val EXTRA_START_TICKET = "start_ticket"
        private const val NOTIFICATION_ID = 11
        private val startup = DeviceServiceStartup<LoginScope>()
        private var runningService: PlaybackService? = null
        private fun parseTime(value: String) = runCatching { Instant.parse(value).toEpochMilli() }.getOrNull()

        // Activity calls this on the main looper, before offering a local recording test.
        fun channelOpenOrStarting(): Boolean = PlaybackStatus.running || startup.hasPending()

        fun start(context: Context, deviceId: String, scope: LoginScope, stopVersion: Int): Boolean {
            if (!AppState.api.isCurrent(scope) || scope.installationRevoked ||
                stopVersion != PlaybackStatus.stopVersion.get()) return false
            val launch = startup.request(scope, deviceId, stopVersion)
            val intent = Intent(context, PlaybackService::class.java).putExtra(EXTRA_START_TICKET, launch.ticket)
            try {
                if (context.startForegroundService(intent) != null) return true
            } catch (_: IllegalStateException) {
                // Android can make the app ineligible between the visible check and this call.
            } catch (_: SecurityException) {
                // Keep registration and let the operator retry the Android service start.
            }
            startup.discard(launch.ticket)
            return false
        }

        // Called on the main looper so approval can only reach the service already running there.
        fun arm(deviceId: String, scene: PlaybackScene, approval: SceneActivationApproval) {
            runningService?.armCurrentConnection(deviceId, scene, approval)
        }

        // Activity actions and the notification command are dispatched on the main looper.
        fun stop() {
            PlaybackStatus.stopVersion.incrementAndGet()
            PlaybackStatus.sceneApproval = null
            startup.cancel()
            runningService?.stopFromLocalRequest()
        }

        fun disarm() {
            val wasArmed = PlaybackStatus.armed
            PlaybackStatus.stopVersion.incrementAndGet()
            PlaybackStatus.sceneApproval = null
            runningService?.apply {
                stopAudio("已停止本机送音")
                if (wasArmed) noticeIssue = PLAYBACK_STOP_REVIEW
                updateNotification()
            }
        }
    }
}
