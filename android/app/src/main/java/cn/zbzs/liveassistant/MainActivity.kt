package cn.zbzs.liveassistant

import android.Manifest
import android.app.Activity
import android.app.AlertDialog
import android.app.NotificationManager
import android.content.ActivityNotFoundException
import android.content.ClipData
import android.content.ClipboardManager
import android.content.Intent
import android.content.pm.PackageManager
import android.content.res.ColorStateList
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.ColorFilter
import android.graphics.Paint
import android.graphics.PixelFormat
import android.graphics.RadialGradient
import android.graphics.Shader
import android.graphics.Typeface
import android.graphics.drawable.Drawable
import android.graphics.drawable.GradientDrawable
import android.media.AudioDeviceCallback
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import android.provider.Settings
import android.text.Editable
import android.text.InputType
import android.text.TextUtils
import android.text.TextWatcher
import android.view.Gravity
import android.view.View
import android.view.WindowManager
import android.view.inputmethod.EditorInfo
import android.view.inputmethod.InputMethodManager
import android.widget.AdapterView
import android.widget.ArrayAdapter
import android.widget.Button
import android.widget.CheckBox
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.Spinner
import android.widget.TextView
import android.widget.Toast
import org.json.JSONArray
import org.json.JSONObject
import java.io.IOException
import java.net.URLEncoder
import java.time.Instant
import java.time.LocalDateTime
import java.time.OffsetDateTime
import java.time.ZoneId
import java.time.format.DateTimeFormatter
import java.time.format.ResolverStyle
import java.util.UUID
import java.util.concurrent.Executors
import java.util.concurrent.Future
import java.util.concurrent.atomic.AtomicBoolean

/**
 * Lightweight ambient backdrop used by the mobile prototype. It keeps the
 * frosted-space look available without a dependency on a separate rendering
 * library, while cards remain ordinary accessible Android views.
 */
private class AmbientBackdrop(private val baseColor: Int) : Drawable() {
    private val paint = Paint(Paint.ANTI_ALIAS_FLAG)

    override fun draw(canvas: Canvas) {
        canvas.drawColor(baseColor)
        val radius = (bounds.width().coerceAtLeast(bounds.height()) * 0.72f).coerceAtLeast(1f)
        drawGlow(canvas, bounds.width() * 0.12f, bounds.height() * 0.08f, Color.argb(42, 99, 102, 241), radius)
        drawGlow(canvas, bounds.width() * 0.92f, bounds.height() * 0.62f, Color.argb(34, 14, 165, 233), radius * 0.82f)
        paint.shader = null
    }

    private fun drawGlow(canvas: Canvas, x: Float, y: Float, color: Int, radius: Float) {
        paint.shader = RadialGradient(x, y, radius, color, Color.TRANSPARENT, Shader.TileMode.CLAMP)
        canvas.drawRect(0f, 0f, bounds.width().toFloat(), bounds.height().toFloat(), paint)
    }

    override fun setAlpha(alpha: Int) = Unit
    override fun setColorFilter(colorFilter: ColorFilter?) = Unit
    @Suppress("DEPRECATION")
    override fun getOpacity(): Int = PixelFormat.TRANSLUCENT
}

class MainActivity : Activity() {
    private val main = Handler(Looper.getMainLooper())
    private val jobs = Executors.newSingleThreadExecutor()
    private val sceneStatusJobs = Executors.newSingleThreadExecutor()
    private val commentJobs = Executors.newSingleThreadExecutor()
    private val sharedContentJobs = Executors.newFixedThreadPool(2)
    private val sourceCheckJobs = Executors.newSingleThreadExecutor()
    private lateinit var usb: UsbAudio
    private val api get() = AppState.api
    private var currentPage = "直播"
    private var localDiagnostics = false
    private var loggedIn = false
    private var busy = false
    private var failure = ""
    private var notice = ""
    private var deviceId = ""
    private var config: ApiReply? = null
    private var pendingModelMode: Pair<LoginScope, String>? = null
    private var captureModelModeSelection: (() -> Unit)? = null
    private var rooms = listOf<JSONObject>()
    private var firstRoomAvailable: Boolean? = null
    private var roomsReadFailed = false
    private var settingsReadFailed = false
    private var reloadOnForeground = false
    private var restoreOnForeground = false
    private var checkedLocalInstallation: Pair<LoginScope, String>? = null
    private var restoringLocalScene = false
    private var reloadSharedContentOnForeground = false
    private var voices = listOf<JSONObject>()
    private var faqs = listOf<JSONObject>()
    private val voiceRead = SharedContentRead<LoginScope>()
    private val faqRead = SharedContentRead<LoginScope>()
    private var session: JSONObject? = null
    private var selectedRoom = ""
    private var temporaryLiveRoom: Pair<LoginScope, String>? = null
    private var liveRoomSelector: Spinner? = null
    private var selectedMode = "shadow"
    private var selectedNarration = false
    private var faqScope: LoginScope? = null
    private var faqRoom: FaqRoomTarget? = null
    private var faqView: LinearLayout? = null
    private val faqEditors = mutableMapOf<String, FaqEditor>()
    private var factView: LinearLayout? = null
    private val factRooms = RoomDrafts<LoginScope, FactRoomEditor>()
    private var narrationView: LinearLayout? = null
    private val narrationRooms = RoomDrafts<LoginScope, NarrationEditor>()
    private var serverAddress = ""
    private var usernameValue = ""
    private var passwordValue = ""
    private var currentActionKey: ActionKey? = null
    private var pendingTransfer: DeviceTransferRequest? = null
    private var transferInFlight = false
    private var createSessionKey: ActionKey? = null
    private var deviceStatus: TextView? = null
    private var sessionStatus: TextView? = null
    private var sessionRecovery: TextView? = null
    private var currentPlaybackStatus: TextView? = null
    private var playbackWaiting: TextView? = null
    private var playbackReceipt: TextView? = null
    private var livePlayback: LivePlaybackSnapshot? = null
    private var playbackRequestedAt: Long? = null
    private var currentSceneStatus = CurrentSceneStatus()
    @Volatile private var liveViewEpoch = 0
    @Volatile private var sceneStatusVersion = 0L
    private var routeStatus: TextView? = null
    private var refreshDeviceActions: ((Boolean) -> Unit)? = null
    private var deviceConnectionRequest: DeviceConnectionRequest? = null
    private var commentPanel: LinearLayout? = null
    private var recentComments: List<RecentComment>? = null
    private var commentRequest = 0
    private var commentsLoading = false
    private var showCommentLoading = false
    private var commentsFailed = false
    private var diagnosticDialog: AlertDialog? = null
    private var refreshDiagnosticControls: (() -> Unit)? = null
    private val listenerWrites = ListenerRegistrationWrites<LoginScope>()
    private var audioReadinessDialog: AlertDialog? = null
    private var providerUsageDialog: AlertDialog? = null
    private var startReadinessDialog: AlertDialog? = null
    private var sceneEndDialog: AlertDialog? = null
    private var roomDialog: AlertDialog? = null
    private var transferDialog: AlertDialog? = null
    private var passwordDialog: AlertDialog? = null
    private var replyPreviewDialog: AlertDialog? = null
    private var loopbackAttempt: UsbLoopbackVerification.Attempt? = null
    private val loopbackPermission = UsbLoopbackPermission<LoginScope>()
    @Volatile private var trialAllowed = false
    @Volatile private var voicePreview: VoicePreviewRequest? = null
    private var voicePreviewRoute: AudioDeviceCallback? = null
    private var selectedPreviewVoice = ""
    private var previousDefaultVoice = ""
    private var voicePreviewMessage = ""
    private var voicePreviewStatus: TextView? = null
    private var voicePreviewButton: Button? = null
    private var voicePreviewStop: Button? = null
    private val foregroundAuth = ForegroundAuthChecks<LoginScope>()
    private var checkedQualification: Pair<LoginScope, String>? = null
    private var qualificationStatus: TextView? = null
    private var refreshingSession = false
    private var installationDialog: AlertDialog? = null

    private val statusPoll = object : Runnable {
        override fun run() {
            val visit = foregroundAuth.foregroundVisit ?: return
            if (!applyForegroundRevocation()) {
                if (clearRevokedLocalScene()) render() else updateStatus()
            }
            if (loggedIn && !busy) {
                if (reloadOnForeground) reload()
                else if (restoreOnForeground && currentPage == "直播") restoreLocalScene()
            }
            val available = session
            val scope = api.loginScope
            val scenePolling = currentPage == "直播" && available != null && available.text("status") !in terminalStates
            if (loggedIn && !busy && !refreshingSession && scope != null && available != null && scenePolling) {
                refreshingSession = true
                val poll = SceneStatusPoll(scope, available, visit, liveViewEpoch, sceneStatusVersion)
                fun canSend() = poll.canSend(api.loginScope, foregroundAuth.foregroundVisit, liveViewEpoch, sceneStatusVersion)
                val requestedAt = SystemClock.elapsedRealtime()
                sceneStatusJobs.execute {
                    val result = if (canSend()) runCatching {
                        api.call("GET", "app/sessions/${available.text("id")}", expectedScope = scope,
                            canSend = ::canSend).data
                    } else null
                    main.post {
                        refreshingSession = false
                        if (isDestroyed || result == null) return@post
                        val authError = result.exceptionOrNull() as? ApiError
                        if (foregroundAuth.confirmRevocation(scope, authError?.status, api.loginScope)) {
                            applyForegroundRevocation()
                            return@post
                        }
                        if (busy || !poll.matches(api.loginScope, session, foregroundAuth.foregroundVisit,
                                liveViewEpoch, sceneStatusVersion)) return@post
                        if (result.isSuccess) foregroundAuth.sceneAuthenticated(scope, visit, SystemClock.elapsedRealtime())
                        result.onSuccess { updated ->
                            val sceneChanged = available.text("status") != updated.text("status") ||
                                available.optLong("generation") != updated.optLong("generation")
                            val changed = sceneChanged ||
                                available.optBoolean("narration_enabled") != updated.optBoolean("narration_enabled") ||
                                awaitingDeviceTransfer(available) != awaitingDeviceTransfer(updated)
                            val accepted = updated.text("id") == available.text("id") && acceptSession(updated, requestedAt)
                            if (!accepted && session === available) markSceneReadFailed()
                            if (accepted && sceneChanged && failure == ACTIVATION_OUTCOME_UNKNOWN) failure = ""
                            if (changed || !accepted) render() else updateStatus()
                            refreshComments()
                        }.onFailure { error ->
                            markSceneReadFailed()
                            updateStatus()
                            if (error is ApiError) {
                                when (error.status) {
                                    401, 403 -> {
                                        handleError(error)
                                        render()
                                    }
                                    404 -> {
                                        releaseLocalScene("此场次已不可用，已清除本机记录。")
                                        render()
                                    }
                                }
                            }
                            val currentScope = api.loginScope
                            if (poll.matches(currentScope, session, foregroundAuth.foregroundVisit, liveViewEpoch, sceneStatusVersion)) {
                                foregroundAuth.beginAfterSceneFailure(SystemClock.elapsedRealtime(), scope, visit,
                                    currentScope, busy, authError?.status)?.let(::runForegroundLoginProbe)
                            }
                        }
                    }
                }
            } else if (loggedIn) checkIdleForegroundLogin(scope, scenePolling || refreshingSession)
            main.postDelayed(this, 1800)
        }
    }

    private fun checkIdleForegroundLogin(scope: LoginScope?, scenePolling: Boolean) {
        foregroundAuth.beginIdle(SystemClock.elapsedRealtime(), scope, busy, scenePolling)
            ?.let(::runForegroundLoginProbe)
    }

    private fun runForegroundLoginProbe(probe: ForegroundAuthChecks.Probe<LoginScope>) {
        commentJobs.execute {
            val result = if (foregroundAuth.canSend(probe) && api.isCurrent(probe.scope)) runCatching {
                api.checkForegroundLogin(probe.scope) { foregroundAuth.canSend(probe) }
            } else null
            main.post {
                if (isDestroyed) return@post
                val failure = result?.exceptionOrNull() as? ApiError
                val canUseAccount = foregroundAuth.finishIdle(probe, failure?.status, api.loginScope)
                val account = result?.getOrNull()
                if (canUseAccount && account != null && api.isCurrent(probe.scope)) {
                    checkedQualification = probe.scope to account.qualificationText()
                    updateQualificationStatus()
                }
                applyForegroundRevocation()
            }
        }
    }

    private fun applyForegroundRevocation(): Boolean {
        if (!loggedIn || busy || foregroundAuth.foregroundVisit == null) return false
        val apiScope = api.loginScope
        val expiredScope = foregroundAuth.takeRevocation(apiScope, apiScope == null && !api.hasCredentials) ?: return false
        synchronized(api) {
            val currentScope = api.loginScope
            if (currentScope != null && currentScope !== expiredScope) return false
            if (currentScope == null && api.hasCredentials) return false
            handleError(ApiError(401, "登录会话已失效，请重新登录。"))
        }
        render()
        return true
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        AppState.initialize(this)
        usb = UsbAudio(this)
        serverAddress = api.origin
        render()
        if (api.hasCredentials) submit({ api.restore() }) {
            loggedIn = true
            foregroundAuth.useLogin(api.loginScope)
            reload()
        }
    }

    override fun onStart() {
        super.onStart()
        foregroundAuth.enterForeground()
        if (loggedIn && currentPage == "直播" && needsLocalSceneRestore()) restoreOnForeground = true
        if (loggedIn && reloadSharedContentOnForeground) {
            reloadSharedContentOnForeground = false
            reloadVoiceList()
            reloadFaqList()
        }
        main.post(statusPoll)
    }

    override fun onStop() {
        foregroundAuth.leaveForeground()
        main.removeCallbacks(statusPoll)
        liveViewEpoch++
        diagnosticDialog?.dismiss()
        audioReadinessDialog?.dismiss()
        providerUsageDialog?.dismiss()
        installationDialog?.dismiss()
        startReadinessDialog?.dismiss()
        transferDialog?.dismiss()
        sceneEndDialog?.dismiss()
        passwordDialog?.dismiss()
        replyPreviewDialog?.dismiss()
        reloadSharedContentOnForeground = voiceRead.state == SharedContentReadState.LOADING ||
            faqRead.state == SharedContentReadState.LOADING
        voiceRead.discardPending()
        faqRead.discardPending()
        playbackRequestedAt = null
        currentSceneStatus = currentSceneStatus.awaitingRead()
        cancelVoicePreview("已停止试听。")
        cancelLoopback()
        deviceConnectionRequest = null
        trialAllowed = false
        usb.stop()
        super.onStop()
    }

    override fun onDestroy() {
        foregroundAuth.leaveForeground()
        diagnosticDialog?.dismiss()
        audioReadinessDialog?.dismiss()
        providerUsageDialog?.dismiss()
        startReadinessDialog?.dismiss()
        sceneEndDialog?.dismiss()
        roomDialog?.dismiss()
        transferDialog?.dismiss()
        passwordDialog?.dismiss()
        replyPreviewDialog?.dismiss()
        cancelVoicePreview()
        cancelLoopback()
        jobs.shutdown()
        sceneStatusJobs.shutdown()
        commentJobs.shutdownNow()
        sharedContentJobs.shutdownNow()
        sourceCheckJobs.shutdown()
        super.onDestroy()
    }

    private fun render() {
        captureModelModeSelection?.invoke()
        captureModelModeSelection = null
        if (pendingModelMode?.first?.let(api::isCurrent) == false) pendingModelMode = null
        faqView = null
        factView = null
        narrationView = null
        temporaryLiveRoom?.let { (scope, roomId) ->
            if (!api.isCurrent(scope) || rooms.none { it.text("id") == roomId }) temporaryLiveRoom = null
        }
        liveRoomSelector = null
        val background = linear().apply {
            background = AmbientBackdrop(BACKGROUND)
            setClipToPadding(false)
        }
        background.setOnApplyWindowInsetsListener { view, insets ->
            @Suppress("DEPRECATION")
            val top = insets.systemWindowInsetTop
            @Suppress("DEPRECATION")
            val bottom = insets.systemWindowInsetBottom
            view.setPadding(0, top, 0, bottom)
            insets
        }
        val page = linear().apply { setPadding(dp(20), dp(22), dp(20), dp(20)) }
        val scroll = ScrollView(this).apply {
            isFillViewport = true
            addView(page)
        }
        background.addView(scroll, LinearLayout.LayoutParams(-1, 0, 1f))
        deviceStatus = null
        sessionStatus = null
        sessionRecovery = null
        currentPlaybackStatus = null
        playbackWaiting = null
        playbackReceipt = null
        routeStatus = null
        refreshDeviceActions = null
        commentPanel = null
        voicePreviewStatus = null
        voicePreviewButton = null
        voicePreviewStop = null
        qualificationStatus = null
        val signedIn = loggedIn
        if (signedIn) {
            when (currentPage) {
                "直播" -> livePage(page)
                "回复" -> repliesPage(page)
                "设备" -> devicePage(page)
                else -> accountPage(page)
            }
            background.addView(LinearLayout(this).apply {
                gravity = Gravity.CENTER
                setPadding(dp(12), dp(5), dp(12), dp(5))
                this.background = rounded(Color.argb(224, 255, 255, 255), 22, Color.argb(145, 255, 255, 255))
                elevation = dp(3).toFloat()
                listOf("直播", "内容", "我的").forEach { tab ->
                    val targetPage = if (tab == "内容") "回复" else tab
                    val item = button(tab, currentPage == targetPage) {
                        failure = ""
                        notice = ""
                        if (targetPage != currentPage) {
                            cancelVoicePreview("已停止试听。")
                            cancelLoopback()
                            liveViewEpoch++
                            diagnosticDialog?.dismiss()
                            audioReadinessDialog?.dismiss()
                            providerUsageDialog?.dismiss()
                            startReadinessDialog?.dismiss()
                            roomDialog?.dismiss()
                            replyPreviewDialog?.dismiss()
                            playbackRequestedAt = null
                            currentSceneStatus = currentSceneStatus.awaitingRead()
                        }
                        currentPage = targetPage
                        render()
                        if (targetPage == "直播") {
                            if (!needsLocalSceneRestore()) refreshComments()
                            else if (!restoringLocalScene) restoreLocalScene()
                        }
                        if (targetPage == "回复") {
                            api.loginScope?.let { scope ->
                                factRooms.selection(scope)?.takeIf { it.items == null }?.let { loadKnowledge(scope, it) }
                            }
                        }
                    }.apply { if (restoringLocalScene) isEnabled = true }
                    addView(item, LinearLayout.LayoutParams(0, dp(45), 1f).apply { setMargins(dp(3), 0, dp(3), 0) })
                }
            })
        } else if (localDiagnostics) {
            devicePage(page)
            page.action("返回登录", false) {
                cancelLoopback()
                localDiagnostics = false
                render()
            }
        } else {
            loginPage(page)
        }
        setContentView(background)
        background.requestApplyInsets()
        updateStatus()
    }

    private fun loginPage(page: LinearLayout) {
        page.setPadding(dp(24), dp(52), dp(24), dp(24))
        page.addView(TextView(this).apply {
            text = "▥"
            textSize = 28f
            gravity = Gravity.CENTER
            setTextColor(INK)
            background = rounded(MINT, 19)
        }, LinearLayout.LayoutParams(dp(61), dp(61)))
        page.heading("直播助手", 36)
        page.description("使用商户账号登录，准备直播间和 USB 设备。")
        status(page)
        val server = if (BuildConfig.DEBUG) page.field("服务地址", serverAddress, "https://服务地址",
            InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_URI) else null
        val username = page.field("账号", usernameValue, "请输入商户账号")
        val password = page.field("密码", passwordValue, "请输入密码",
            InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_PASSWORD)
        val rememberDevice = CheckBox(this).apply {
            text = "记住本机"
            setTextColor(INK)
            buttonTintList = ColorStateList.valueOf(ACCENT)
            isChecked = true
        }
        page.addView(rememberDevice, LinearLayout.LayoutParams(-1, dp(48)))
        page.action(if (busy) "正在连接…" else "登录") {
            server?.let { serverAddress = it.text.toString() }
            usernameValue = username.text.toString().trim()
            passwordValue = password.text.toString()
            if (usernameValue.isEmpty() || passwordValue.isEmpty()) {
                failure = "请输入商户账号和密码"
                render()
                return@action
            }
            getSystemService(InputMethodManager::class.java).hideSoftInputFromWindow(password.windowToken, 0)
            submit({
                api.login(usernameValue, passwordValue, server?.let { serverAddress }, rememberDevice.isChecked)
            }) {
                PlaybackService.stop()
                signOut()
                serverAddress = api.origin
                loggedIn = true
                foregroundAuth.useLogin(api.loginScope)
                currentPage = "直播"
                reload()
            }
        }.isEnabled = !busy && api.canLogin
        if (!api.canLogin) page.description(SERVICE_ORIGIN_REQUIRED)
        page.action("离线 USB 自检", false) {
            server?.let { serverAddress = it.text.toString() }
            usernameValue = username.text.toString().trim()
            passwordValue = ""
            localDiagnostics = true
            render()
        }
        page.action("查看新版界面原型", false) {
            startActivity(Intent(this, ComposePrototypeActivity::class.java))
        }
    }

    private fun livePage(page: LinearLayout) {
        page.description(api.user?.text("workspace_name").orEmpty().ifEmpty { "直播工作区" })
        page.heading("直播")
        status(page)
        page.showRoomConfigurationStatus()

        val live = session
        val history = live?.text("status") in terminalStates
        val active = live != null && !history
        val card = page.card()
        card.heading("直播间", 18)
        if (needsLocalSceneRestore()) {
            card.description(when {
                restoringLocalScene -> "正在核对本机场次。"
                active -> "本机场次状态待核对，可重新读取。"
                else -> "请先核对本机场次，再准备新场次。"
            })
            card.action("重新核对本机场次", false) { restoreLocalScene() }
        }
        if (active) {
            val roomId = live.text("room_id")
            val roomLabel = live.text("room_label").ifEmpty { roomId }
            val sessionId = live.text("id")
            card.description(roomLabel)
            card.description(if (live.text("mode") == "attended") "值守播报" else "影子观察")
            if (roomId.isNotEmpty()) card.action("语音准备状态", false) {
                showAudioReadiness(roomId, roomLabel) {
                    session?.let { it.text("id") == sessionId && it.text("room_id") == roomId &&
                        it.text("status") !in terminalStates } == true
                }
            }
            if (roomId.isNotEmpty() && live.text("status") in listOf("ready", "paused")) {
                card.action("开播检查", false) { checkSceneStart(live) }
            }
        } else if (rooms.isEmpty()) {
            card.description(when (firstRoomAvailable) {
                true -> "已有获准直播间可添加。添加后即可选择用于本场助播。"
                false -> "暂无获准直播间。请联系管理员授权，再刷新直播间。"
                null -> if (busy) "正在读取直播间…" else "暂时无法确认直播间授权。请刷新后重试。"
            })
            if (firstRoomAvailable != false) card.action("添加获准直播间") { addRoom() }
            card.action("刷新直播间", false) { reload() }
        } else {
            val scope = api.loginScope
            val shownRooms = rooms
            val roomIds = shownRooms.map { it.text("id") }
            val defaultRoomId = config?.data?.text("default_room_id").orEmpty()
            if (config?.etag != null && !settingsReadFailed) {
                val savedRoom = shownRooms.firstOrNull { it.text("id") == defaultRoomId }
                if (defaultRoomId.isEmpty()) card.description("工作区默认房间尚未设置")
                else savedRoom?.let { card.description("工作区默认房间  ${it.text("label")}") }
            }
            val initialRoomId = selectedLiveRoomId(roomIds, defaultRoomId, scope, temporaryLiveRoom)
            val roomChoice = card.selector(shownRooms.map { it.text("label") }, roomIds.indexOf(initialRoomId))
            liveRoomSelector = roomChoice
            fun currentRoom(): JSONObject? {
                if (scope == null || !api.isCurrent(scope) || currentPage != "直播" || liveRoomSelector !== roomChoice ||
                    !roomChoice.isAttachedToWindow || session?.let { it.text("status") !in terminalStates } == true) {
                    return null
                }
                val id = roomIds.getOrNull(roomChoice.selectedItemPosition) ?: return null
                return rooms.firstOrNull { it.text("id") == id }
            }
            fun rememberRoom(id: String) {
                if (scope != null && api.isCurrent(scope)) temporaryLiveRoom = scope to id
            }
            var lastRoomId = initialRoomId
            fun observeRoomChoice(roomId: String) {
                if (roomId == lastRoomId) return
                rememberRoom(roomId)
                lastRoomId = roomId
            }
            roomChoice.onItemSelectedListener = object : AdapterView.OnItemSelectedListener {
                override fun onItemSelected(parent: AdapterView<*>?, view: View?, position: Int, id: Long) {
                    currentRoom()?.text("id")?.let(::observeRoomChoice)
                }

                override fun onNothingSelected(parent: AdapterView<*>?) = Unit
            }
            val modeChoice = card.selector(listOf("影子观察", "值守播报"), if (selectedMode == "attended") 1 else 0)
            val narrationChoice = CheckBox(this).apply {
                text = "开启空闲讲解"
                setTextColor(INK)
                buttonTintList = ColorStateList.valueOf(ACCENT)
                isEnabled = !busy && selectedMode == "attended"
                isChecked = selectedMode == "attended" && selectedNarration
                setOnCheckedChangeListener { _, checked -> selectedNarration = checked }
            }
            card.addView(narrationChoice)
            modeChoice.onItemSelectedListener = object : AdapterView.OnItemSelectedListener {
                override fun onItemSelected(parent: AdapterView<*>?, view: View?, position: Int, id: Long) {
                    selectedMode = if (position == 1) "attended" else "shadow"
                    narrationChoice.isEnabled = !busy && selectedMode == "attended"
                    if (selectedMode != "attended") narrationChoice.isChecked = false
                }

                override fun onNothingSelected(parent: AdapterView<*>?) = Unit
            }
            fun currentTarget(): LiveStartTarget? {
                val room = currentRoom() ?: return null
                val mode = if (modeChoice.selectedItemPosition == 1) "attended" else "shadow"
                return LiveStartTarget(room.text("id"), mode, mode == "attended" && narrationChoice.isChecked)
            }
            fun checkSelection(confirmStart: Boolean) {
                val target = currentTarget() ?: return
                observeRoomChoice(target.roomId)
                val label = currentRoom()?.text("label").orEmpty()
                val start: (() -> Unit)? = if (confirmStart) {
                    {
                        selectedRoom = target.roomId
                        selectedMode = target.mode
                        createAndStart(target.roomId, target.mode, target.narrationEnabled)
                    }
                } else null
                showStartReadiness(target, label, ::currentTarget, start)
            }
            card.action("准备并启动助播") { checkSelection(confirmStart = true) }.isEnabled = !busy && hasCheckedLocalScene()
            card.action("开播检查", false) { checkSelection(confirmStart = false) }
            card.action("设为下次默认房间", false) {
                val chosen = currentRoom() ?: return@action
                val id = chosen.text("id")
                rememberRoom(id)
                selectedRoom = id
                updateSettings("default_room_id", id)
            }
            card.action("语音准备状态", false) {
                val room = currentRoom() ?: return@action
                val roomId = room.text("id")
                showAudioReadiness(roomId, room.text("label").ifEmpty { roomId }) {
                    currentRoom()?.text("id") == roomId
                }
            }
        }
        if (!active || live.text("status") == "ready" || pendingTransfer != null) {
            card.action(if (pendingTransfer == null) "接手其他设备的场次" else "核对上次换机结果", false) {
                val previous = pendingTransfer
                if (previous == null) loadTransferChoices() else confirmTransfer(previous, retry = true)
            }
        }

        page.card().apply {
            heading(if (history) "最近一次场次" else "场次与送音", 18)
            if (history) {
                live?.text("room_label")?.takeIf(String::isNotEmpty)?.let { description(it) }
                description(if (live?.text("source") == "fixture") "本地联调" else "抖音评论源")
            }
            val sceneDevice = live?.text("device_id").orEmpty().ifEmpty { deviceId }
            if (sceneDevice.isNotEmpty()) description("设备  \${sceneDevice.takeLast(8)}")
            currentSceneStatus.confirmedAt?.let {
                description("状态更新时间  \${DIAGNOSTIC_TIME.format(it.atZone(ZoneId.systemDefault()))}")
            }
            heading("预检摘要", 16)
            val selectedRoomId = live?.text("room_id").orEmpty().ifEmpty { this@MainActivity.selectedRoom }
            val selectedRoomInfo = rooms.firstOrNull { it.text("id") == selectedRoomId }
            val authorization = when {
                selectedRoomId.isEmpty() -> "待选择直播间"
                roomsReadFailed -> "暂无法读取授权"
                selectedRoomInfo == null -> "待配置授权"
                selectedRoomInfo.optBoolean("allow_playback") -> "值守播报已授权"
                else -> "仅允许影子观察"
            }
            val source = when {
                live == null -> "待开播检查"
                live.text("source") == "fixture" -> "本地联调已连接"
                live.text("source").isNotEmpty() -> "抖音评论源已连接"
                else -> "待检查评论源"
            }
            val voice = when {
                voiceRead.state == SharedContentReadState.LOADING && voices.isEmpty() -> "正在读取音色"
                voiceRead.state == SharedContentReadState.UNAVAILABLE -> "暂无法读取音色"
                config?.data?.text("voice_profile_id").orEmpty().isEmpty() -> "未设置默认音色"
                else -> "默认音色已配置"
            }
            val usbStatus = when {
                live?.text("mode") != "attended" && live == null && selectedMode != "attended" -> "影子观察无需 USB"
                verifiedUsb() && PlaybackStatus.connected -> "USB 回送与设备通道正常"
                verifiedUsb() -> "USB 回送已通过，待连接设备"
                else -> "USB 音频待验证"
            }
            description("直播间授权  $authorization")
            description("评论源  $source")
            description("音色  $voice")
            description("USB 音频  $usbStatus")
            sessionStatus = description("").apply { accessibilityLiveRegion = View.ACCESSIBILITY_LIVE_REGION_POLITE }
            sessionRecovery = description("").apply { accessibilityLiveRegion = View.ACCESSIBILITY_LIVE_REGION_POLITE }
            if (!history) {
                deviceStatus = description("")
                heading("当前播报", 16)
                currentPlaybackStatus = description("")
                playbackWaiting = description("")
                playbackReceipt = description("")
            }
            if (active) {
                if (live.text("mode") == "attended") {
                    val narrationEnabled = live.optBoolean("narration_enabled")
                    description(if (narrationEnabled) "空闲讲解已开启" else "空闲讲解已关闭")
                    if (live.text("status") == "active") {
                        action(if (narrationEnabled) "关闭空闲讲解" else "开启空闲讲解", false) {
                            issue(if (narrationEnabled) "narration_off" else "narration_on")
                        }
                    }
                }
                when (live.text("status")) {
                    "ready" -> action("启动本场助播") { checkSceneStart(live, SceneCheckControl.START) }
                        .isEnabled = !busy && hasCheckedLocalScene()
                    "paused" -> action("恢复助播") {
                        checkSceneStart(live, SceneCheckControl.RESUME)
                    }.isEnabled = !busy && !awaitingDeviceTransfer(live)
                    "active", "starting" -> action("暂停助播") { issue("pause", localStop = true) }
                }
                if (live.text("status") != "stopping") {
                    action("人工接管", false) { issue("takeover", localStop = true) }
                    action("结束助播", false) { confirmSceneEnd(live) }
                }
            }
            action("本机急停", false, alwaysEnabled = true) {
                startReadinessDialog?.dismiss()
                cancelVoicePreview("已停止试听。")
                cancelLoopback()
                trialAllowed = false
                PlaybackService.stop()
                usb.stop()
                notice = "已停止本机送音"
                render()
            }
            action("检查 USB 音频设备", false) {
                currentPage = "设备"
                render()
            }
            if (live != null) action(if (history) "最近场次诊断" else "场次诊断", false) { showDiagnostics(live.text("id")) }
        }
        page.card().apply {
            heading(if (history) "最近场次弹幕" else "最近弹幕", 18)
            if (live != null) action("刷新弹幕", false) { refreshComments(manual = true) }
            commentPanel = linear().also { addView(it) }
            renderComments()
        }
        if (active || rooms.isNotEmpty()) {
            page.action("添加获准直播间", false) { addRoom() }
            page.action("刷新共享配置", false) { reload() }
        }
    }

    private fun repliesPage(page: LinearLayout) {
        page.description("商品事实、讲解话术与声音")
        page.heading("内容")
        status(page)
        page.showRoomConfigurationStatus()
        faqRoomCard(page)

        knowledgeCard(page)
        narrationCard(page)
        modelModeCard(page)
        page.card().apply {
            heading("当前音色", 18)
            sharedContentReadStatus("音色列表", voiceRead, ::reloadVoiceList)
            val choices = voices.filter { it.text("id").isNotEmpty() }
            val saved = config?.data?.text("voice_profile_id").orEmpty()
            val labels = choices.associate { it.text("id") to it.text("label").ifEmpty { it.text("name") } }
            val display = voicePickerDisplay(saved, labels, selectedPreviewVoice, previousDefaultVoice)
            previousDefaultVoice = saved
            choosePreviewVoice(display.selectedId)
            description(if (saved.isNotEmpty() && saved !in labels && voiceRead.state != SharedContentReadState.CURRENT)
                "默认音色  等待核对可用列表" else display.savedLabel)
            val selectedVoiceProfile = choices.firstOrNull { it.text("id") == display.selectedId }
            val voiceProvider = selectedVoiceProfile?.text("provider").orEmpty()
            val voiceModel = selectedVoiceProfile?.text("model").orEmpty()
            if (voiceProvider.isNotEmpty() || voiceModel.isNotEmpty()) {
                val providerLabel = when (voiceProvider) {
                    "aliyun_cosyvoice" -> "阿里云 CosyVoice"
                    "minimax" -> "MiniMax"
                    else -> voiceProvider.ifEmpty { "未指定供应商" }
                }
                val modelLabel = voiceModel.ifEmpty { "默认模型" }
                description("合成配置  $providerLabel · $modelLabel")
            }
            if (choices.isEmpty()) {
                cancelVoicePreview()
                if (voiceRead.state == SharedContentReadState.CURRENT) {
                    description("没有可用的音色。请在「我的」同步配置，仍无可用音色时联系管理员。")
                }
            } else {
                val scope = api.loginScope
                val selected = choices.indexOfFirst { it.text("id") == display.selectedId } + 1
                val picker = selector(listOf("选择可用音色") + labels.values, selected)
                fun pickedVoice() = if (scope == null || !api.isCurrent(scope) || currentPage != "回复" ||
                    !picker.isAttachedToWindow) "" else choices.getOrNull(picker.selectedItemPosition - 1)?.text("id").orEmpty()
                val save = action("保存音色") {
                    val id = pickedVoice().ifEmpty { return@action }
                    cancelVoicePreview("已停止试听。")
                    updateSettings("voice_profile_id", id)
                }.apply { isEnabled = !busy && display.selectedId.isNotEmpty() }
                picker.onItemSelectedListener = object : AdapterView.OnItemSelectedListener {
                    override fun onItemSelected(parent: AdapterView<*>?, view: View?, position: Int, id: Long) {
                        if (!picker.isAttachedToWindow || scope == null || !api.isCurrent(scope)) return
                        val voiceId = pickedVoice()
                        choosePreviewVoice(voiceId)
                        save.isEnabled = !busy && voiceId.isNotEmpty()
                    }

                    override fun onNothingSelected(parent: AdapterView<*>?) = Unit
                }
                description("开播前可通过 USB 试听所选音色。请先确认抖音或录音程序当前未采集此设备。")
                if (!voicePreviewUsbReady(outputPresent = usb.route().output != null, verified = verifiedUsb())) {
                    description("试听前请到「设备」完成 USB 麦克风回送验证。验证通过后返回本页即可试听。")
                }
                voicePreviewButton = action("用 USB 试听音色", false) {
                    val id = pickedVoice().ifEmpty { return@action }
                    choosePreviewVoice(id)
                    startVoicePreview(id)
                }
                voicePreviewStop = action("停止试听", false, alwaysEnabled = true) {
                    cancelVoicePreview("已停止试听。")
                }
                voicePreviewStatus = description("").apply { accessibilityLiveRegion = View.ACCESSIBILITY_LIVE_REGION_POLITE }
                refreshVoicePreviewControls()
            }
            description("新的回复任务使用已保存的音色。")
        }
        page.action("刷新已发布内容", false) { reload() }
    }

    private fun faqRoomCard(page: LinearLayout) {
        val scope = api.loginScope?.takeIf(foregroundAuth::ownsLogin) ?: return
        if (faqScope !== scope) {
            faqScope = scope
            faqRoom = null
            faqEditors.clear()
        }
        val card = page.card()
        faqView = card
        card.heading("共享问答", 18)
        card.sharedContentReadStatus("问答列表", faqRead, ::reloadFaqList)
        val authorized = rooms.mapNotNull { room ->
            val id = room.text("id")
            if (id.isEmpty() || faqEditors[id]?.publishDenied == true) null
            else FaqRoomTarget(id, room.text("label").ifEmpty { room.text("room_key").ifEmpty { id } })
        }
        val selection = faqRoomSelection(authorized, faqRoom, config?.data?.text("default_room_id").orEmpty())
        val target = selection.target
        faqRoom = target
        if (authorized.isEmpty() && target == null) {
            card.description("请先添加获准直播间。")
            return
        }
        fun currentView() = faqView === card && card.isAttachedToWindow && currentPage == "回复" &&
            api.isCurrent(scope) && foregroundAuth.ownsLogin(scope)
        val choices = if (target != null && !selection.canPublish) authorized + target else authorized
        val placeholder = if (target == null) listOf("选择问答直播间") else emptyList()
        val chooseRoom = card.selector(placeholder + choices.map { room ->
            if (room.id == target?.id && !selection.canPublish) "${room.label}（授权不可用）" else room.label
        }, choices.indexOfFirst { it.id == target?.id } + placeholder.size).apply { isEnabled = !busy }
        chooseRoom.onItemSelectedListener = object : AdapterView.OnItemSelectedListener {
            override fun onItemSelected(parent: AdapterView<*>?, view: View?, position: Int, id: Long) {
                if (busy || !currentView()) return
                val chosen = choices.getOrNull(chooseRoom.selectedItemPosition - placeholder.size) ?: return
                if (chosen.id == faqRoom?.id || authorized.none { it.id == chosen.id }) return
                replyPreviewDialog?.dismiss()
                faqRoom = chosen
                render()
            }

            override fun onNothingSelected(parent: AdapterView<*>?) = Unit
        }
        if (target == null) return

        val editor = faqEditors.getOrPut(target.id) { FaqEditor() }
        card.description("问答直播间  ${target.label}")
        if (selection.canPublish) card.action("试算已审回复", false) {
            if (currentView() && !busy) showReplyPreview(scope, target)
        }
        if (!selection.canPublish) card.description("该房间授权当前不可用。已保留填写内容，刷新授权后可继续发布。")
        val items = faqs.filter { faqRoomMatches(target.id, it.text("room_id")) }
        val index = items.indexOfFirst { it.text("id") == editor.id }
        val current = items.getOrNull(index)
        val choice = card.selector(listOf("新建问答") + items.map { it.text("question") }, index + 1).apply { isEnabled = !busy }
        val open = card.action("打开所选问答", false) { }
        current?.let {
            val published = it.optInt("published_revision")
            val savedDraft = it.optInt("draft_revision")
            card.description(if (published > 0) "已发布版本 $published" else "尚无已发布版本")
            if (savedDraft > 0 && savedDraft != published) card.description("已保存草稿版本 $savedDraft")
        }
        val question = card.field("问题", editor.draft.question, "观众常问的问题").apply { isEnabled = !busy }
        val answer = card.field("回复", editor.draft.answer, "已确认可播报的答复", lines = 4).apply { isEnabled = !busy }
        fun enteredDraft() = editor.draft.copy(question = question.text.toString(), answer = answer.text.toString())
        observeText(question, answer) { if (currentView() && !busy) editor.draft = enteredDraft() }
        open.setOnClickListener {
            val visit = foregroundAuth.foregroundVisit ?: return@setOnClickListener
            if (!currentView() || busy || !faqEditorIsCurrent(scope, target, editor)) return@setOnClickListener
            val id = items.getOrNull(choice.selectedItemPosition - 1)?.text("id").orEmpty()
            val entered = enteredDraft()
            editor.draft = entered
            fun openSelected() {
                if (!currentView() || busy || foregroundAuth.foregroundVisit != visit ||
                    !faqEditorIsCurrent(scope, target, editor) || editor.draft !== entered) return
                if (id.isEmpty()) {
                    faqEditors[target.id] = FaqEditor(publishDenied = editor.publishDenied)
                    render()
                } else readRoomFaq(scope, target, editor, id)
            }
            if (entered.hasUnsavedChanges()) {
                confirm("放弃未保存的填写？", "打开所选问答将替换当前表单。") { openSelected() }
            } else openSelected()
        }
        if (editor.draft.needsRefresh && editor.id.isNotEmpty()) {
            card.action("读取最新版本并保留我的填写", false) {
                if (!currentView() || busy) return@action
                editor.draft = enteredDraft()
                readRoomFaq(scope, target, editor, editor.id, keepInput = true)
            }
        }
        card.action("预览话术", false) {
            val message = answer.text.toString().trim()
            AlertDialog.Builder(this).setTitle("话术预览")
                .setMessage(message.ifEmpty { "请先输入回复内容。" })
                .setPositiveButton("关闭", null).show()
        }
        fun save(publish: Boolean) {
            if (!currentView() || busy) return
            val entered = enteredDraft()
            editor.draft = entered
            when {
                entered.question.isBlank() || entered.answer.isBlank() -> failure = "请输入问题和回复内容"
                entered.needsRefresh -> failure = "请先读取最新版本，再确认保存。"
                else -> {
                    saveFaq(scope, target, editor, entered, publish)
                    return
                }
            }
            render()
        }
        card.action("保存草稿", false) { save(publish = false) }.isEnabled = !busy && selection.canPublish
        card.action("保存并发布") { save(publish = true) }.isEnabled = !busy && selection.canPublish
        if (current != null && current.optInt("published_revision") > 0 &&
            editor.draft.etag != null && !editor.draft.needsRefresh) {
            card.action("撤回已发布版本", false) {
                if (!currentView() || busy) return@action
                editor.draft = enteredDraft()
                val id = editor.id
                val etag = editor.draft.etag ?: return@action
                confirm("撤回已发布问答", "撤回后，这个版本将停止用于播报。已保存的草稿和当前填写会保留。") {
                    withdrawFaq(scope, target, editor, id, etag)
                }
            }
        }
    }

    private fun choosePreviewVoice(voiceId: String) {
        if (selectedPreviewVoice == voiceId) return
        selectedPreviewVoice = voiceId
        if (!cancelVoicePreview("所选音色已变化，试听已停止。")) showVoicePreviewMessage("")
    }

    private fun startVoicePreview(voiceId: String) {
        if (busy || voicePreview != null || !loggedIn || currentPage != "回复" || selectedPreviewVoice != voiceId) return
        val user = api.user ?: return
        val route = usb.route()
        val output = route.output?.id
        val problem = when {
            api.installationRevoked -> INSTALLATION_REVOKED_MESSAGE
            !voicePreviewSceneAllowsPlayback(session?.text("status").orEmpty()) -> "请先结束当前助播场次，再进行试听。"
            PlaybackStatus.running -> "请在设备页先关闭设备通道，再进行试听。"
            output == null -> "未检测到 USB 音频输出，请检查设备连接。"
            !voicePreviewUsbReady(outputPresent = true, verified = verifiedUsb()) ->
                "请先在设备页完成 USB 麦克风回送验证，再试听音色。"
            else -> null
        }
        if (problem != null) {
            showVoicePreviewMessage(problem)
            return
        }
        val request = VoicePreviewRequest(voiceId, user.text("id"), user.text("workspace_id"), api.origin,
            checkNotNull(output), route.input?.id, PlaybackStatus.stopVersion.get())
        trialAllowed = true
        voicePreview = request
        voicePreviewRoute = usb.observe {
            if (voicePreview === request && !request.matchesRoute(usb.route())) {
                cancelVoicePreview("USB 路由已变化，试听已停止。")
            }
        }
        showVoicePreviewMessage("正在获取试听音频…")
        commentJobs.execute {
            val result = runCatching {
                if (!voicePreviewStillValid(request)) throw IOException("试听条件已变化")
                val path = "voice-profiles/${URLEncoder.encode(request.voiceId, "UTF-8")}/preview"
                val audio = api.call("POST", path, json()).data
                if (!voicePreviewStillValid(request)) throw IOException("试听条件已变化")
                val preview = decodeVoicePreview(request.voiceId, audio.text("voice_profile_id"), audio.text("format"),
                    audio.text("source"), audio.optInt("duration_ms", -1), audio.text("sha256"), audio.text("wav_base64"))
                usb.play(preview.pcm.forUsb(), { voicePreviewStillValid(request) }, onPlaying = {
                    main.post {
                        if (voicePreview === request) {
                            showVoicePreviewMessage(if (preview.fixture) "正在通过 USB 播放联调测试音…" else "正在通过 USB 试听所选音色…")
                        }
                    }
                })
                preview.fixture
            }
            main.post {
                if (isDestroyed || voicePreview !== request) return@post
                val error = result.exceptionOrNull()
                if (error is ApiError && (error.status == 401 || error.status == 403 && !api.hasCredentials)) {
                    cancelVoicePreview()
                    handleError(error)
                    render()
                    return@post
                }
                val message = when {
                    !voicePreviewStillValid(request) -> "试听条件已变化，已停止。"
                    error is ApiError && error.code == "http_error" && error.status == 404 -> "当前服务暂未提供音色试听。"
                    error != null -> error.message ?: "试听失败，请重试。"
                    result.getOrThrow() -> "USB 试听已完成 · 本地联调测试音"
                    else -> "USB 音色试听已完成。"
                }
                cancelVoicePreview(message)
            }
        }
    }

    private fun voicePreviewStillValid(request: VoicePreviewRequest): Boolean {
        if (!trialAllowed || voicePreview !== request || PlaybackStatus.running || api.installationRevoked ||
            request.stopVersion != PlaybackStatus.stopVersion.get() || request.origin != api.origin) return false
        val user = api.user ?: return false
        return request.userId == user.text("id") && request.workspaceId == user.text("workspace_id") &&
            request.matchesRoute(usb.route())
    }

    private fun cancelVoicePreview(message: String = ""): Boolean {
        if (voicePreview == null) return false
        voicePreview = null
        trialAllowed = false
        voicePreviewRoute?.let(usb::forget)
        voicePreviewRoute = null
        usb.stop()
        showVoicePreviewMessage(message)
        return true
    }

    private fun showVoicePreviewMessage(message: String) {
        voicePreviewMessage = message
        refreshVoicePreviewControls()
    }

    private fun refreshVoicePreviewControls() {
        val active = voicePreview != null
        voicePreviewButton?.isEnabled = !busy && !active && selectedPreviewVoice.isNotEmpty() &&
            voicePreviewUsbReady(outputPresent = usb.route().output != null, verified = verifiedUsb())
        voicePreviewStop?.visibility = if (active) View.VISIBLE else View.GONE
        voicePreviewStatus?.apply {
            text = voicePreviewMessage
            visibility = if (voicePreviewMessage.isNotEmpty()) View.VISIBLE else View.GONE
        }
    }

    private fun modelModeCard(page: LinearLayout) {
        val scope = api.loginScope?.takeIf(foregroundAuth::ownsLogin) ?: return
        val card = page.card()
        card.heading("模型辅助", 18)
        val saved = config?.data?.text("reply_model_mode")
        val savedIndex = MODEL_MODES.indexOfFirst { it.first == saved }
        val pending = pendingModelMode?.takeIf { it.first === scope }?.second
        val selected = pending?.let { mode -> MODEL_MODES.indexOfFirst { it.first == mode } } ?: savedIndex.coerceAtLeast(0)
        val picker = card.selector(MODEL_MODES.map { it.second }, selected)
        picker.isEnabled = !busy
        fun currentView() = picker.isAttachedToWindow && api.isCurrent(scope) && foregroundAuth.ownsLogin(scope)
        // Read the shown selection before a repaint can replace the spinner.
        captureModelModeSelection = {
            val index = picker.selectedItemPosition
            if (picker.isEnabled && currentView() && index != selected) {
                MODEL_MODES.getOrNull(index)?.let { pendingModelMode = scope to it.first }
            }
        }
        if (pending != null && savedIndex >= 0 && selected != savedIndex) {
            card.description("当前已保存  ${MODEL_MODES[savedIndex].second}")
        }
        val agentProvider = config?.data?.text("agent_provider").orEmpty()
        val agentAppId = config?.data?.text("agent_app_id").orEmpty()
        val agentFallback = config?.data?.text("agent_fallback_mode").orEmpty()
        if (agentProvider.isNotEmpty() || agentAppId.isNotEmpty()) {
            val fallbackLabel = when (agentFallback) {
                "fallback" -> "兜底话术"
                "faq" -> "回退已审核回复"
                else -> agentFallback.ifEmpty { "未设置回退" }
            }
            card.description("智能体  ${agentProvider.ifEmpty { "未指定供应商" }} · 应用 ${agentAppId.ifEmpty { "未绑定" }} · $fallbackLabel")
        }
        card.description("此设置由工作区共享。模型按获准房间选择已审回复，影子观察只记录。未绑定智能体时仍使用已审核资料和规则。")
        card.action("保存模型模式", false) {
            if (busy || currentPage != "回复" || !currentView()) return@action
            val mode = MODEL_MODES.getOrNull(picker.selectedItemPosition)?.first ?: return@action
            pendingModelMode = scope to mode
            if (mode != "off" && rooms.isEmpty()) {
                failure = "请先添加获准直播间"
                render()
            } else {
                updateSettings("reply_model_mode", mode)
            }
        }
    }

    private fun knowledgeCard(page: LinearLayout) {
        val scope = api.loginScope?.takeIf(foregroundAuth::ownsLogin) ?: return
        factRooms.useScope(scope)
        val card = page.card()
        factView = card
        card.heading("商品事实", 18)
        val room = factRooms.selection(scope) ?: preferredRoom("")?.let { selectFactRoom(scope, it) }
        if (room == null) {
            card.description("请先添加获准直播间")
            return
        }
        rooms.firstOrNull { it.text("id") == room.roomId }?.let { room.label = boundRoomLabel(it) }
        fun currentView() = factView === card && card.isAttachedToWindow && currentPage == "回复" &&
            factRoomIsCurrent(scope, room)
        val roomIds = rooms.map { it.text("id") }.filter(String::isNotEmpty)
        val choices = if (room.roomId in roomIds) roomIds else roomIds + room.roomId
        val mayWrite = factRoomCanWrite(room)
        val roomSelector = card.selector(choices.map { id ->
            if (id == room.roomId && !mayWrite) "${room.label}（授权不可用）"
            else rooms.firstOrNull { it.text("id") == id }?.let(::boundRoomLabel) ?: room.label
        }, choices.indexOf(room.roomId)).apply { isEnabled = !busy }
        card.action("加载或刷新所选房间", false) {
            if (!currentView() || busy) return@action
            val id = choices.getOrNull(roomSelector.selectedItemPosition) ?: return@action
            val selected = rooms.firstOrNull { it.text("id") == id }
            val target = selected?.let { selectFactRoom(scope, it) } ?: return@action
            if (factRoomCanWrite(target)) loadKnowledge(scope, target) else render()
        }
        card.description("当前编辑房间  ${room.label}")
        if (!mayWrite) card.description("该房间授权当前不可用。填写内容会保留，刷新共享配置后可再次核对。")
        val items = room.items
        if (items == null) {
            card.description("选择直播间后读取商品事实")
            return
        }
        if (items.isEmpty()) card.description("这个直播间还没有商品事实")
        val labels = items.map {
            val published = it.optInt("published_revision")
            val draftVersion = it.optInt("draft_revision")
            val draftLabel = if (published > 0 && published != draftVersion) " · 草稿 v$draftVersion" else ""
            "${it.text("product")} · ${factStatus(it)}$draftLabel"
        }
        val selected = items.indexOfFirst { it.text("id") == room.draft?.saved?.data?.text("id") }
        val itemSelector = card.selector(listOf("新建商品事实") + labels, selected + 1).apply { isEnabled = !busy }
        card.action("打开所选条目", false) {
            if (!currentView() || busy || !factRoomCanWrite(room)) return@action
            val id = items.getOrNull(itemSelector.selectedItemPosition - 1)?.text("id").orEmpty()
            val active = room.draft
            fun openSelected() {
                if (!currentView() || busy || !factRoomCanWrite(room) || room.draft !== active) return
                if (id.isEmpty()) {
                    room.draft = FactDraft(FactForm())
                    room.requestKey = null
                    render()
                } else readFact(scope, room, id)
            }
            val savedForm = active?.saved?.data?.let(FactForm::from) ?: FactForm()
            if (active != null && active.form != savedForm) {
                confirm("放弃未保存的填写？", "打开所选商品事实将替换当前表单。") { openSelected() }
            } else openSelected()
        }.isEnabled = !busy && mayWrite
        room.draft?.let { editFact(card, scope, room, it, ::currentView) }
    }

    private fun preferredRoom(roomId: String): JSONObject? =
        rooms.firstOrNull { it.text("id") == roomId }
            ?: session?.takeIf { it.text("status") !in terminalStates }?.let { active ->
                rooms.firstOrNull { it.text("id") == active.text("room_id") }
            }
            ?: rooms.firstOrNull { it.text("id") == selectedRoom }
            ?: rooms.firstOrNull()

    private fun boundRoomLabel(room: JSONObject): String =
        room.text("label").ifEmpty { room.text("room_key").ifEmpty { room.text("id") } }

    private fun selectFactRoom(scope: LoginScope, room: JSONObject): FactRoomEditor? {
        val id = room.text("id")
        val label = boundRoomLabel(room)
        return factRooms.select(scope, id) { FactRoomEditor(id, label) }?.also { it.label = label }
    }

    private fun factRoomIsCurrent(scope: LoginScope, room: FactRoomEditor): Boolean =
        loggedIn && api.isCurrent(scope) && foregroundAuth.ownsLogin(scope) && factRooms.isCurrent(scope, room.roomId, room)

    private fun factRoomCanWrite(room: FactRoomEditor): Boolean =
        !room.writeDenied && rooms.any { it.text("id") == room.roomId }

    private fun loadKnowledge(scope: LoginScope, room: FactRoomEditor) {
        if (!factRoomCanWrite(room)) return
        val encodedRoomId = URLEncoder.encode(room.roomId, "UTF-8")
        submitFact(scope, room, {
            collection("products?room_id=$encodedRoomId&limit=100", scope).onEach {
                checkFactRoom(room, it)
            }
        }) { items ->
            room.items = items
        }
    }

    private fun factStatus(item: JSONObject): String {
        val revision = item.optInt("published_revision")
        if (revision <= 0) return "未发布"
        val expiry = runCatching {
            OffsetDateTime.parse(item.text("published_expires_at")).toInstant()
        }.getOrNull()
        return if (expiry != null && !expiry.isAfter(Instant.now())) "已到期 v$revision" else "已发布 v$revision"
    }

    private fun editFact(card: LinearLayout, scope: LoginScope, room: FactRoomEditor, draft: FactDraft,
                         currentView: () -> Boolean) {
        val saved = draft.saved?.data
        if (saved != null) card.description("草稿 v${saved.optInt("draft_revision")} · ${factStatus(saved)}")
        val product = card.field("商品名", draft.form.product, "商品名称")
        val fact = card.field("商品事实 / 卖点", draft.form.fact, "写清楚用途、材质、卖点、适用人群等", lines = 3)
        val expiry = card.field("到期时间（选填）", draft.form.expiry, "本地时间 YYYY-MM-DD HH:mm")
        fun canEdit() = currentView() && factRooms.canEdit(scope, room.roomId, room, busy)
        listOf(product, fact, expiry).forEach { it.isEnabled = !busy }
        fun readDraft(): FactDraft = draft.copy(form = FactForm(
            product.text.toString().trim(), fact.text.toString().trim(), expiry.text.toString().trim()
        )).also { room.draft = it }
        observeText(product, fact, expiry) { if (canEdit()) readDraft() }

        if (draft.needsRefresh) {
            card.action("读取最新版本并保留填写", false) {
                if (!canEdit()) return@action
                val id = saved?.text("id").orEmpty()
                if (id.isNotEmpty()) readFact(scope, room, id, readDraft().form)
            }
            return
        }
        val mayWrite = factRoomCanWrite(room)
        card.action("保存草稿") {
            if (canEdit() && factRoomCanWrite(room)) saveFact(scope, room, readDraft())
        }.isEnabled = !busy && mayWrite
        if (saved != null) {
            card.action("发布并生成话术") {
                if (canEdit() && factRoomCanWrite(room)) openFactPublishCountDialog(scope, room, readDraft(), false)
            }.isEnabled = !busy && mayWrite
            card.action("发布草稿", false) {
                if (canEdit() && factRoomCanWrite(room)) updateFactPublication(scope, room, readDraft(), "publish")
            }.isEnabled = !busy && mayWrite
            if (saved.optInt("published_revision") > 0) {
                card.action("撤回已发布版本", false) {
                    if (!canEdit()) return@action
                    val entered = readDraft()
                    confirm("撤回商品事实", "撤回后停止用于新的回复，草稿会保留。") {
                        if (canEdit() && room.draft === entered) updateFactPublication(scope, room, entered, "withdraw")
                    }
                }
            }
        } else {
            card.action("发布并生成话术") {
                if (canEdit() && factRoomCanWrite(room)) openFactPublishCountDialog(scope, room, readDraft(), true)
            }.isEnabled = !busy && mayWrite
        }
    }

    private fun checkFactRoom(room: FactRoomEditor, item: JSONObject, expectedId: String = ""): JSONObject {
        val id = item.text("id")
        if (item.text("room_id") != room.roomId || id.isEmpty() || expectedId.isNotEmpty() && id != expectedId) {
            throw IOException("服务器返回的商品事实与当前房间不一致。")
        }
        return item
    }

    private fun readFact(scope: LoginScope, room: FactRoomEditor, id: String, retainedForm: FactForm? = null) {
        submitFact(scope, room, {
            api.call("GET", "products/$id", expectedScope = scope).also { checkFactRoom(room, it.data, id) }
        }) { result ->
            applyFact(room, result, retainedForm)
            if (retainedForm != null) notice = "已读取最新版本，保留了当前填写。请核对后再操作。"
        }
    }

    private fun factPayload(form: FactForm): JSONObject? {
        if (form.product.isEmpty() || form.fact.isEmpty()) {
            failure = "请填写商品名和商品事实"
            render()
            return null
        }
        if (form.fact.codePointCount(0, form.fact.length) > 200) {
            failure = "商品事实最多 200 字"
            render()
            return null
        }
        val expiry = if (form.expiry.isEmpty()) null else runCatching {
            val offset = runCatching { OffsetDateTime.parse(form.expiry) }.getOrNull()
            if (offset != null) offset.toInstant() else {
                val local = LocalDateTime.parse(form.expiry, FACT_LOCAL_TIME)
                val validOffset = ZoneId.systemDefault().rules.getValidOffsets(local).single()
                local.toInstant(validOffset)
            }
        }.getOrElse {
            failure = "到期时间格式为 YYYY-MM-DD HH:mm，遇到时区切换可填写带偏移量的 ISO 时间"
            render()
            return null
        }
        return json("product" to form.product, "fact" to form.fact, "expires_at" to expiry?.toString())
    }

    private fun saveFact(scope: LoginScope, room: FactRoomEditor, draft: FactDraft) {
        val payload = factPayload(draft.form) ?: return
        val id = draft.saved?.data?.text("id").orEmpty()
        val etag = draft.saved?.etag
        if (id.isEmpty()) payload.put("room_id", room.roomId)
        val requestKey = if (id.isEmpty()) factKey(room, "create:$payload") else null
        submitFact(scope, room, {
            val result = if (id.isEmpty()) api.call("POST", "products", payload, idempotencyKey = requestKey,
                expectedScope = scope)
            else api.call("PATCH", "products/$id", payload, etag = etag
                ?: throw IOException("请先读取草稿版本"), expectedScope = scope)
            result.also { checkFactRoom(room, it.data, id) }
        }) { result ->
            applyFact(room, result)
            notice = "商品事实草稿已保存"
        }
    }

    private fun updateFactPublication(scope: LoginScope, room: FactRoomEditor, draft: FactDraft, action: String) {
        val saved = draft.saved ?: return
        if (action == "publish") {
            val current = factPayload(draft.form) ?: return
            val stored = factPayload(FactForm.from(saved.data)) ?: return
            if (current.toString() != stored.toString()) {
                failure = "请先保存当前填写，再发布草稿。"
                render()
                return
            }
        }
        val id = saved.data.text("id")
        val key = factKey(room, "$action:$id:${saved.etag}")
        submitFact(scope, room, {
            api.call("POST", "products/$id/$action", json(), etag = saved.etag
                ?: throw IOException("请先读取草稿版本"), idempotencyKey = key, expectedScope = scope)
                .also { checkFactRoom(room, it.data, id) }
        }) { result ->
            applyFact(room, result, if (action == "withdraw") draft.form else null)
            notice = if (action == "publish") "商品事实已发布" else "已撤回商品事实，草稿已保留"
        }
    }

    private fun publishFactWorkflow(scope: LoginScope, room: FactRoomEditor, draft: FactDraft, count: Int) {
        val saved = draft.saved ?: return
        val current = factPayload(draft.form) ?: return
        val stored = factPayload(FactForm.from(saved.data)) ?: return
        if (current.toString() != stored.toString()) {
            failure = "请先保存当前填写，再发布并生成话术。"
            render()
            return
        }
        val id = saved.data.text("id")
        submitFact(scope, room, {
            val confirmedKnowledge = api.call("POST", "products/$id/enrich", json(),
                idempotencyKey = UUID.randomUUID().toString(), expectedScope = scope).let {
                api.call("POST", "products/$id/knowledge", json(),
                    idempotencyKey = UUID.randomUUID().toString(), expectedScope = scope)
            }
            val narration = api.call("POST", "products/$id/narration/generate", json("count" to count),
                idempotencyKey = UUID.randomUUID().toString(), expectedScope = scope)
            val items = narration.data.optJSONArray("items") ?: throw IOException("服务器未返回生成的话术")
            val lineIds = (0 until items.length()).mapNotNull {
                items.optJSONObject(it)?.text("id")?.takeIf(String::isNotEmpty)
            }
            if (lineIds.isEmpty()) throw IOException("服务器未生成有效话术")
            api.call("POST", "products/$id/narration/confirm", json("line_ids" to JSONArray(lineIds)),
                idempotencyKey = UUID.randomUUID().toString(), expectedScope = scope)
            val audio = api.call("POST", "products/$id/audio", json(),
                idempotencyKey = UUID.randomUUID().toString(), expectedScope = scope)
            val generated = audio.data.optInt("generated", -1)
            val total = audio.data.optInt("total", -1)
            if (generated < 0 || total < 0 || generated < total) {
                throw IOException("讲解音频尚未全部生成，请稍后重试")
            }
            api.call("POST", "products/$id/publish", json(), etag = confirmedKnowledge.etag,
                idempotencyKey = UUID.randomUUID().toString(), expectedScope = scope)
        }) { result ->
            applyFact(room, result)
            notice = "商品已发布，知识库、$count 条话术和音频已准备"
        }
    }

    private fun createAndPublishFactWorkflow(scope: LoginScope, room: FactRoomEditor, draft: FactDraft, count: Int) {
        val payload = factPayload(draft.form) ?: return
        payload.put("room_id", room.roomId)
        val requestKey = factKey(room, "create-publish:$payload")
        submitFact(scope, room, {
            val created = api.call("POST", "products", payload, idempotencyKey = requestKey, expectedScope = scope)
                .also { checkFactRoom(room, it.data) }
            val id = created.data.text("id")
            if (id.isEmpty()) throw IOException("服务器未返回商品编号")
            api.call("POST", "products/$id/enrich", json(),
                idempotencyKey = UUID.randomUUID().toString(), expectedScope = scope)
            val confirmedKnowledge = api.call("POST", "products/$id/knowledge", json(),
                idempotencyKey = UUID.randomUUID().toString(), expectedScope = scope)
            val narration = api.call("POST", "products/$id/narration/generate", json("count" to count),
                idempotencyKey = UUID.randomUUID().toString(), expectedScope = scope)
            val items = narration.data.optJSONArray("items") ?: throw IOException("服务器未返回生成的话术")
            val lineIds = (0 until items.length()).mapNotNull {
                items.optJSONObject(it)?.text("id")?.takeIf(String::isNotEmpty)
            }
            if (lineIds.isEmpty()) throw IOException("服务器未生成有效话术")
            api.call("POST", "products/$id/narration/confirm", json("line_ids" to JSONArray(lineIds)),
                idempotencyKey = UUID.randomUUID().toString(), expectedScope = scope)
            val audio = api.call("POST", "products/$id/audio", json(),
                idempotencyKey = UUID.randomUUID().toString(), expectedScope = scope)
            val generated = audio.data.optInt("generated", -1)
            val total = audio.data.optInt("total", -1)
            if (generated < 0 || total < 0 || generated < total) {
                throw IOException("讲解音频尚未全部生成，请稍后重试")
            }
            api.call("POST", "products/$id/publish", json(), etag = confirmedKnowledge.etag,
                idempotencyKey = UUID.randomUUID().toString(), expectedScope = scope)
                .also { checkFactRoom(room, it.data, id) }
        }) { result ->
            applyFact(room, result)
            notice = "商品已发布，知识库、$count 条话术和音频已准备"
        }
    }

    private fun openFactPublishCountDialog(scope: LoginScope, room: FactRoomEditor, draft: FactDraft, create: Boolean) {
        if (!factRoomIsCurrent(scope, room) || busy) return
        val content = linear().apply { setPadding(dp(22), dp(6), dp(22), dp(10)) }
        val count = content.field("生成话术条数", "15", "1 至 50", InputType.TYPE_CLASS_NUMBER)
        content.description("发布前会依次确认知识库、话术并准备音频。")
        val dialog = AlertDialog.Builder(this).setTitle("发布并生成话术")
            .setView(ScrollView(this).apply { addView(content) })
            .setPositiveButton("继续", null).setNegativeButton("取消", null).create()
        dialog.setOnShowListener {
            dialog.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener {
                val value = count.text.toString().trim().toIntOrNull()
                if (value == null || value !in 1..50) {
                    count.error = "请输入 1 至 50 的整数"
                    return@setOnClickListener
                }
                dialog.dismiss()
                if (create) createAndPublishFactWorkflow(scope, room, draft, value)
                else publishFactWorkflow(scope, room, draft, value)
            }
        }
        dialog.show()
    }

    private fun factKey(room: FactRoomEditor, signature: String): String =
        room.requestKey?.takeIf { it.signature == signature }?.value
            ?: UUID.randomUUID().toString().also { room.requestKey = ActionKey(signature, it) }

    private fun <T> submitFact(scope: LoginScope, room: FactRoomEditor, operation: () -> T, completed: (T) -> Unit) {
        if (!factRoomIsCurrent(scope, room)) return
        submit({
            try {
                operation()
            } catch (error: IOException) {
                throw FactRequestFailure(scope, room, error)
            }
        }) { result ->
            if (factRoomIsCurrent(scope, room)) completed(result)
            render()
        }
    }

    private fun applyFact(room: FactRoomEditor, result: ApiReply, retainedForm: FactForm? = null) {
        val id = result.data.text("id")
        room.items = listOf(result.data) + room.items.orEmpty().filterNot { it.text("id") == id }
        room.draft = FactDraft(retainedForm ?: FactForm.from(result.data), result)
        room.requestKey = null
    }

    private fun narrationCard(page: LinearLayout) {
        val scope = api.loginScope?.takeIf(foregroundAuth::ownsLogin) ?: return
        narrationRooms.useScope(scope)
        val card = page.card()
        narrationView = card
        card.heading("空闲讲解", 18)
        val editor = narrationRooms.selection(scope) ?: preferredRoom("")?.let { selectNarrationRoom(scope, it) }
        if (editor == null) {
            card.description("请先添加获准直播间")
            return
        }
        val authorized = rooms.associateBy { it.text("id") }.filterKeys(String::isNotEmpty)
        authorized[editor.roomId]?.let { editor.roomLabel = boundRoomLabel(it) }
        val choices = if (editor.roomId in authorized) authorized.keys.toList() else authorized.keys.toList() + editor.roomId
        val authorizedEditor = narrationAuthorized(editor)
        fun currentView() = narrationView === card && card.isAttachedToWindow && currentPage == "回复" &&
            narrationCurrent(scope, editor)
        val roomSelector = card.selector(choices.map { id ->
            if (id == editor.roomId && !authorizedEditor) "${editor.roomLabel}（授权不可用）"
            else authorized[id]?.let(::boundRoomLabel) ?: editor.roomLabel
        }, choices.indexOf(editor.roomId)).apply { isEnabled = !busy }
        card.action("加载或刷新所选房间", false) {
            if (!currentView() || busy) return@action
            val id = choices.getOrNull(roomSelector.selectedItemPosition) ?: return@action
            val selected = rooms.firstOrNull { it.text("id") == id } ?: return@action
            val chosen = selectNarrationRoom(scope, selected) ?: return@action
            loadNarrationProducts(scope, chosen)
        }.isEnabled = !busy && authorized.isNotEmpty()
        card.description("当前编辑房间  ${editor.roomLabel}")
        if (!authorizedEditor) {
            card.description("该房间授权当前不可用。请同步共享配置后再核对。")
            return
        }
        val products = editor.products
        if (products == null) {
            card.description("选择房间后读取商品")
            return
        }
        if (products.isEmpty()) {
            card.description("该房间还没有已发布商品，请先在「商品事实」里新增并发布。")
            return
        }
        val productIndex = products.indexOfFirst { it.text("id") == editor.productId }.let { if (it < 0) 0 else it }
        val productSelector = card.selector(products.map { it.text("product") }, productIndex).apply { isEnabled = !busy }
        card.action("打开所选商品话术", false) {
            if (!currentView() || busy) return@action
            val product = products.getOrNull(productSelector.selectedItemPosition) ?: return@action
            editor.productId = product.text("id")
            editor.productLabel = product.text("product")
            loadNarrationLines(scope, editor)
        }.isEnabled = !busy
        if (editor.productLabel.isNotEmpty()) card.description("商品话术  ${editor.productLabel}")
        if (!editor.loaded) {
            card.description("点击「打开所选商品话术」查看")
            return
        }
        if (editor.readFailed) {
            card.description("讲解话术读取失败，请重新打开所选商品。")
            return
        }
        card.description("已确认 ${editor.confirmedCount()} / ${editor.lines.size} 条")
        editor.lines.forEach { line ->
            val status = if (line.text("status") == "confirmed") "已确认" else "待确认"
            card.description("#${line.optInt("position")} · ${line.text("angle")} · $status")
            card.description(line.text("text"))
            if (line.text("status") != "confirmed") {
                card.action("确认此条", false) { confirmNarrationLine(scope, editor, line.text("id")) }
            }
        }
        card.action("生成 / 追加话术") { openNarrationCountDialog(scope, editor) }
        card.action("一键确认", false) { confirmAllNarration(scope, editor) }
    }

    private fun selectNarrationRoom(scope: LoginScope, room: JSONObject): NarrationEditor? {
        val id = room.text("id")
        return narrationRooms.select(scope, id) { NarrationEditor(id, boundRoomLabel(room)) }
    }

    private fun narrationCurrent(scope: LoginScope, editor: NarrationEditor): Boolean =
        loggedIn && api.isCurrent(scope) && foregroundAuth.ownsLogin(scope) &&
            narrationRooms.isCurrent(scope, editor.roomId, editor)

    private fun narrationAuthorized(editor: NarrationEditor): Boolean =
        rooms.any { it.text("id") == editor.roomId }

    private fun loadNarrationProducts(scope: LoginScope, editor: NarrationEditor) {
        if (!narrationCurrent(scope, editor) || !narrationAuthorized(editor) || busy) return
        val encodedRoomId = URLEncoder.encode(editor.roomId, "UTF-8")
        submitNarration(scope, editor, reading = true, {
            collection("products?room_id=$encodedRoomId&limit=100", scope).toList()
        }) { items ->
            editor.products = items
            editor.loaded = false
            editor.lines = emptyList()
            render()
        }
    }

    private fun loadNarrationLines(scope: LoginScope, editor: NarrationEditor) {
        if (!narrationCurrent(scope, editor) || editor.productId.isEmpty() || busy) return
        submitNarration(scope, editor, reading = true, {
            api.call("GET", "products/${editor.productId}/narration", expectedScope = scope)
        }) { result ->
            val arr = result.data.optJSONArray("items")
            editor.lines = if (arr == null) emptyList() else (0 until arr.length()).map(arr::optJSONObject)
            editor.loaded = true
            editor.readFailed = false
            render()
        }
    }

    private fun confirmNarrationLine(scope: LoginScope, editor: NarrationEditor, lineId: String) {
        if (!narrationCurrent(scope, editor) || busy) return
        submitNarration(scope, editor, reading = false, {
            api.call("POST", "products/${editor.productId}/narration/confirm",
                json("line_ids" to JSONArray(listOf(lineId))), idempotencyKey = UUID.randomUUID().toString(),
                expectedScope = scope)
        }) {
            notice = "已确认该条话术"
            loadNarrationLines(scope, editor)
        }
    }

    private fun confirmAllNarration(scope: LoginScope, editor: NarrationEditor) {
        if (!narrationCurrent(scope, editor) || busy) return
        submitNarration(scope, editor, reading = false, {
            api.call("POST", "products/${editor.productId}/narration/confirm",
                json("confirm_all" to true), idempotencyKey = UUID.randomUUID().toString(), expectedScope = scope)
        }) {
            notice = "已一键确认全部话术"
            loadNarrationLines(scope, editor)
        }
    }

    private fun openNarrationCountDialog(scope: LoginScope, editor: NarrationEditor) {
        if (!narrationCurrent(scope, editor) || busy) return
        val content = linear().apply { setPadding(dp(22), dp(6), dp(22), dp(10)) }
        val count = content.field("本次生成条数", "15", "1 至 50", InputType.TYPE_CLASS_NUMBER)
        val dialog = AlertDialog.Builder(this).setTitle("生成 / 追加话术")
            .setView(ScrollView(this).apply { addView(content) })
            .setPositiveButton("生成", null).setNegativeButton("取消", null).create()
        dialog.setOnShowListener {
            dialog.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener {
                val n = count.text.toString().trim().toIntOrNull()
                if (n == null || n !in 1..50) {
                    failure = "条数须为 1 至 50 的整数"
                    render()
                } else {
                    dialog.dismiss()
                    generateNarration(scope, editor, n)
                }
            }
        }
        dialog.show()
    }

    private fun generateNarration(scope: LoginScope, editor: NarrationEditor, count: Int) {
        if (!narrationCurrent(scope, editor) || busy) return
        val hasExisting = editor.lines.isNotEmpty()
        val path = "products/${editor.productId}/narration/${if (hasExisting) "append" else "generate"}"
        submitNarration(scope, editor, reading = false, {
            api.call("POST", path, json("count" to count), idempotencyKey = UUID.randomUUID().toString(),
                expectedScope = scope)
        }) {
            notice = if (hasExisting) "已追加话术" else "已生成话术"
            loadNarrationLines(scope, editor)
        }
    }

    private fun <T> submitNarration(scope: LoginScope, editor: NarrationEditor, reading: Boolean,
                                    operation: () -> T, completed: (T) -> Unit) {
        submit({
            try {
                operation()
            } catch (error: IOException) {
                throw NarrationRequestFailure(scope, editor, reading, error)
            }
        }) { result ->
            if (narrationCurrent(scope, editor)) completed(result)
            render()
        }
    }

    private fun observeText(vararg fields: EditText, changed: () -> Unit) {
        val observer = object : TextWatcher {
            override fun beforeTextChanged(value: CharSequence?, start: Int, count: Int, after: Int) = Unit
            override fun onTextChanged(value: CharSequence?, start: Int, before: Int, count: Int) = Unit
            override fun afterTextChanged(value: Editable?) { changed() }
        }
        fields.forEach { it.addTextChangedListener(observer) }
    }

    private fun showReplyPreview(scope: LoginScope, target: FaqRoomTarget) {
        val visit = foregroundAuth.foregroundVisit ?: return
        replyPreviewDialog?.dismiss()
        val content = linear().apply { setPadding(dp(22), dp(6), dp(22), dp(10)) }
        content.description("问答直播间  ${target.label}")
        content.description("按已发布内容试算。此操作不调用模型，也不播放语音。")
        val question = content.field("测试问题", "", "输入观众可能会问的问题", lines = 3).apply {
            isSaveEnabled = false
            importantForAutofill = View.IMPORTANT_FOR_AUTOFILL_NO
            imeOptions = imeOptions or EditorInfo.IME_FLAG_NO_PERSONALIZED_LEARNING
        }
        val outcome = content.description("").apply { accessibilityLiveRegion = View.ACCESSIBILITY_LIVE_REGION_POLITE }
        val dialog = AlertDialog.Builder(this).setTitle("试算已审回复")
            .setView(ScrollView(this).apply { addView(content) })
            .setPositiveButton("试算", null).setNegativeButton("关闭", null).create()
        val open = AtomicBoolean(true)
        val path = "rooms/${URLEncoder.encode(target.id, "UTF-8")}/reply-preview"
        fun showingTarget() = replyPreviewDialog === dialog && dialog.isShowing && !isDestroyed && loggedIn &&
            foregroundAuth.foregroundVisit == visit && foregroundAuth.ownsLogin(scope) && currentPage == "回复" &&
            faqScope === scope && faqRoom?.id == target.id && faqEditors[target.id]?.publishDenied != true &&
            rooms.any { it.text("id") == target.id }

        observeText(question) { outcome.text = "" }
        dialog.setOnDismissListener {
            open.set(false)
            if (replyPreviewDialog === dialog) replyPreviewDialog = null
        }
        dialog.setOnShowListener {
            val run = dialog.getButton(AlertDialog.BUTTON_POSITIVE)
            run.setOnClickListener {
                if (!showingTarget() || !api.isCurrent(scope)) {
                    dialog.dismiss()
                    return@setOnClickListener
                }
                val text = replyPreviewQuestion(question.text.toString())
                if (text == null) {
                    outcome.setTextColor(ERROR)
                    outcome.text = "请输入 1 至 400 个有效字符的测试问题。"
                    return@setOnClickListener
                }
                getSystemService(InputMethodManager::class.java).hideSoftInputFromWindow(question.windowToken, 0)
                run.isEnabled = false
                question.isEnabled = false
                outcome.setTextColor(MUTED)
                outcome.text = "正在试算…"
                commentJobs.execute {
                    val result = runCatching {
                        api.call("POST", path, json("text" to text), expectedScope = scope,
                            canSend = { open.get() && foregroundAuth.foregroundVisit == visit }).data
                    }
                    main.post {
                        if (!showingTarget()) {
                            if (dialog.isShowing) dialog.dismiss()
                            return@post
                        }
                        val error = result.exceptionOrNull() as? ApiError
                        if (foregroundAuth.confirmRevocation(scope, error?.status, api.loginScope) && applyForegroundRevocation()) {
                            return@post
                        }
                        if (!api.isCurrent(scope)) {
                            dialog.dismiss()
                            return@post
                        }
                        run.isEnabled = true
                        question.isEnabled = true
                        val preview = result.getOrNull()?.let { replyPreviewText(target.id, it) }
                        outcome.setTextColor(if (preview == null) ERROR else INK)
                        outcome.text = preview ?: when {
                            error?.code == "room_authorization_required" -> "房间授权当前不可用。请核对授权并同步配置后重试。"
                            error?.status == 404 || error?.status == 405 -> "当前房间或服务端暂不提供试算。请核对房间和服务端版本。"
                            error?.status == 429 -> "试算较频繁，请稍后重试。"
                            else -> "暂时无法读取试算结果，请重试。"
                        }
                    }
                }
            }
        }
        dialog.window?.setSoftInputMode(WindowManager.LayoutParams.SOFT_INPUT_STATE_ALWAYS_HIDDEN)
        replyPreviewDialog = dialog
        dialog.show()
    }

    private fun replyPreviewText(roomId: String, data: JSONObject): String? {
        val snapshot = replyPreviewSnapshotTime(roomId, data.text("room_id"), data.text("as_of")) ?: return null
        val allowPlayback = data.opt("allow_playback") as? Boolean ?: return null
        val rule = data.optJSONObject("rule") ?: return null
        val action = rule.text("action")
        val decision = replyPreviewRuleLabel(action, rule.text("reason_code")) ?: return null
        val answer = if (action == "speak") rule.text("answer").takeIf(String::isNotBlank) ?: return null else null
        val evidence = if (answer == null) null else {
            val source = rule.optJSONObject("evidence") ?: return null
            replyPreviewEvidenceLabel(source.text("type"), source.optInt("revision"),
                source.text("product"), source.text("topic")) ?: return null
        }
        val model = data.optJSONObject("model") ?: return null
        val offered = model.optJSONArray("candidate_topics") ?: return null
        if (offered.length() > 8) return null
        val topics = (0 until offered.length()).map { offered.opt(it) as? String ?: return null }
        val modelLines = replyPreviewModelLines(model.text("mode"), model.text("status"), topics) ?: return null
        return buildList {
            add(decision)
            if (answer != null) add("已审回复 · $answer")
            if (evidence != null) add(evidence)
            diagnosticTime(rule.text("expires_at"))?.let { add("依据到期 · $it") }
            if (!allowPlayback) add("当前房间授权 · 仅影子观察")
            addAll(modelLines)
            diagnosticTime(snapshot.toString())?.let { add("试算时间 · $it") }
        }.joinToString("\n")
    }

    private fun devicePage(page: LinearLayout) {
        page.description("现场联调")
        page.heading("USB 设备")
        page.action("返回直播", false) {
            currentPage = "直播"
            render()
        }
        status(page)
        page.card().apply {
            heading("设备连接", 18)
            routeStatus = description("")
            deviceStatus = description("")
            if (loggedIn && deviceId.isNotEmpty()) description("设备编号  ${deviceId.takeLast(8)}")
            val instruction = description("").apply { accessibilityLiveRegion = View.ACCESSIBILITY_LIVE_REGION_POLITE }
            fun step(channelOpen: Boolean, verified: Boolean) =
                usbRecoveryStep(channelOpen, PlaybackStatus.connected, verified, loggedIn && !api.installationRevoked)
            var shownStep: UsbRecoveryStep? = null
            val next = action("", alwaysEnabled = true) {
                val current = step(deviceChannelOpen(), verifiedUsb())
                if (current != shownStep) {
                    updateStatus()
                    return@action
                }
                when (current) {
                    UsbRecoveryStep.CLOSE_CHANNEL -> stopDeviceChannelAndTests()
                    UsbRecoveryStep.VERIFY_LOOPBACK, UsbRecoveryStep.OFFLINE_CHECK -> requestUsbLoopback()
                    UsbRecoveryStep.CONNECT_CHANNEL -> requestDeviceConnection()
                    UsbRecoveryStep.CONNECTING, UsbRecoveryStep.READY -> updateStatus()
                }
            }
            val retest = action("重新验证 USB 麦克风回送", false) { requestUsbLoopback() }
            val channelCheck = action("仅连接设备通道检查", false) {
                if (step(deviceChannelOpen(), verifiedUsb()) == UsbRecoveryStep.VERIFY_LOOPBACK) {
                    requestDeviceConnection(requireVerifiedUsb = false)
                } else updateStatus()
            }
            val trial = action("用 USB 试播测试音", false) {
                if (deviceChannelOpen()) {
                    failure = "请先关闭设备通道，再进行独立试播。"
                    render()
                } else {
                    trialAllowed = true
                    submit({ usb.play(Pcm.testTone(), { trialAllowed }) }) {
                        notice = "已完成本机 USB 送音。请确认设备或回录端收到了测试音。"
                        render()
                    }
                }
            }
            val stop = action("停止测试", false, alwaysEnabled = true) { stopDeviceChannelAndTests() }
            val refreshNotifications = if (loggedIn) bindPlaybackNotificationAccess {
                loggedIn && currentPage == "设备" && foregroundAuth.foregroundVisit != null
            } else null
            refreshDeviceActions = { verified ->
                val channelOpen = deviceChannelOpen()
                val recovery = step(channelOpen, verified)
                shownStep = recovery
                if (instruction.text != recovery.instruction) instruction.text = recovery.instruction
                next.visibility = if (recovery.action == null) View.GONE else View.VISIBLE
                next.text = recovery.action.orEmpty()
                next.isEnabled = !busy || recovery == UsbRecoveryStep.CLOSE_CHANNEL
                retest.visibility = if (recovery == UsbRecoveryStep.CONNECT_CHANNEL) View.VISIBLE else View.GONE
                channelCheck.visibility = if (recovery == UsbRecoveryStep.VERIFY_LOOPBACK) View.VISIBLE else View.GONE
                trial.visibility = if (channelOpen) View.GONE else View.VISIBLE
                stop.visibility = if (recovery == UsbRecoveryStep.CLOSE_CHANNEL) View.GONE else View.VISIBLE
                stop.text = if (channelOpen) "关闭设备通道" else "停止测试"
                refreshNotifications?.invoke()
            }
        }
    }

    private fun currentPlaybackNotificationAccess(): PlaybackNotificationAccess {
        val manager = getSystemService(NotificationManager::class.java)
        val permissionGranted = Build.VERSION.SDK_INT < 33 ||
            checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) == PackageManager.PERMISSION_GRANTED
        val channelEnabled = manager.getNotificationChannel(PLAYBACK_NOTIFICATION_CHANNEL)?.let {
            it.importance != NotificationManager.IMPORTANCE_NONE
        }
        return playbackNotificationAccess(permissionGranted, manager.areNotificationsEnabled(), channelEnabled)
    }

    private fun LinearLayout.bindPlaybackNotificationAccess(isCurrent: () -> Boolean): () -> Unit {
        val status = description("").apply { accessibilityLiveRegion = View.ACCESSIBILITY_LIVE_REGION_POLITE }
        val settings = action("打开系统通知设置", false, alwaysEnabled = true) {
            if (isCurrent()) openPlaybackNotificationSettings()
        }
        return {
            val state = currentPlaybackNotificationAccess()
            val label = "通知栏急停 · ${state.label}\n$PLAYBACK_NOTIFICATION_FALLBACK"
            if (status.text != label) status.text = label
            settings.visibility = if (state.offersSettings) View.VISIBLE else View.GONE
        }
    }

    private fun openPlaybackNotificationSettings() {
        val access = currentPlaybackNotificationAccess()
        if (!access.offersSettings) return
        val screens = buildList {
            if (access == PlaybackNotificationAccess.CHANNEL_DISABLED) {
                add(Intent(Settings.ACTION_CHANNEL_NOTIFICATION_SETTINGS)
                    .putExtra(Settings.EXTRA_APP_PACKAGE, packageName)
                    .putExtra(Settings.EXTRA_CHANNEL_ID, PLAYBACK_NOTIFICATION_CHANNEL))
            }
            add(Intent(Settings.ACTION_APP_NOTIFICATION_SETTINGS).putExtra(Settings.EXTRA_APP_PACKAGE, packageName))
            add(Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, Uri.fromParts("package", packageName, null)))
        }
        for (screen in screens) {
            try {
                startActivity(screen)
                startReadinessDialog?.dismiss()
                return
            } catch (_: ActivityNotFoundException) {
                continue
            } catch (_: SecurityException) {
                continue
            }
        }
        Toast.makeText(this, "暂时无法打开系统通知设置。", Toast.LENGTH_SHORT).show()
    }

    private fun deviceChannelOpen(): Boolean = PlaybackService.channelOpenOrStarting() ||
        deviceConnectionRequest?.let { api.isCurrent(it.scope) && it.stopVersion == PlaybackStatus.stopVersion.get() } == true

    private fun stopDeviceChannelAndTests() {
        deviceConnectionRequest = null
        cancelLoopback()
        trialAllowed = false
        usb.stop()
        PlaybackService.stop()
        notice = "已请求停止本机送音"
        render()
    }

    private fun loopbackPageVisible(): Boolean = if (loggedIn) currentPage == "设备" else localDiagnostics

    private fun requestUsbLoopback() {
        if (busy || !loopbackPageVisible()) return
        val visit = foregroundAuth.foregroundVisit ?: return
        val scope = api.loginScope
        if (loggedIn && (scope == null || !foregroundAuth.ownsLogin(scope))) return
        if (deviceChannelOpen()) {
            failure = "请先关闭设备通道，并确认抖音已释放麦克风后再验证。"
            render()
        } else if (checkSelfPermission(Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED) {
            if (loopbackPermission.begin(scope, visit, PlaybackStatus.stopVersion.get())) {
                requestPermissions(arrayOf(Manifest.permission.RECORD_AUDIO), RECORD_PERMISSION)
            }
        } else {
            loopbackPermission.cancel()
            verifyUsbLoopback()
        }
    }

    private fun accountPage(page: LinearLayout) {
        page.description("工作区与登录")
        page.heading("我的")
        status(page)
        page.card().apply {
            heading(api.user?.text("workspace_name").orEmpty().ifEmpty { "我的工作区" }, 18)
            description("账号  " + api.user?.text("username").orEmpty())
            qualificationStatus = description("").apply { accessibilityLiveRegion = View.ACCESSIBILITY_LIVE_REGION_POLITE }
            updateQualificationStatus()
            val qualificationActive = api.user?.let {
                accountQualificationActive(it.text("status"), it.text("valid_until"))
            } == true
            if (!qualificationActive) description("账号当前不可执行直播操作，请联系管理员确认服务资格。")
            description("服务地址  ${api.origin}")
            description("应用版本  ${BuildConfig.VERSION_NAME}")
            description("绑定设备  ${deviceId.takeIf(String::isNotEmpty)?.takeLast(8) ?: "待登记"}")
            description("共享配置版本  ${config?.data?.text("revision").orEmpty().ifEmpty { "待同步" }}")
            showRoomConfigurationStatus()
            if (listOf(voiceRead.state, faqRead.state).any {
                    it == SharedContentReadState.STALE || it == SharedContentReadState.UNAVAILABLE
                }) description("部分内容资料暂未更新，可在「内容」单独重试。")
            action("同步配置", false) { reload() }
            api.loginScope?.takeIf(foregroundAuth::ownsLogin)?.let { scope ->
                action("设备管理", false) { showInstallationManager(scope) }
                    .isEnabled = qualificationActive && !busy
                action("今日服务调用", false) { showProviderUsage(scope) }.isEnabled = qualificationActive && !busy
                action("修改密码", false) { showPasswordChange(scope) }.isEnabled = qualificationActive && !busy
                action("打开网页数据端", false) {
                    if (currentPage == "我的") openMerchantReports(scope)
                }.isEnabled = qualificationActive && !busy
            }
            action("退出当前设备") {
                confirm("退出登录", "退出前停止本机送音。") {
                    cancelVoicePreview()
                    PlaybackService.stop()
                    usb.stop()
                    submit({ runCatching(api::logout) }) {
                        signOut()
                        render()
                    }
                }
            }
        }
    }

    private fun showProviderUsage(scope: LoginScope) {
        val visit = foregroundAuth.foregroundVisit ?: return
        val workspace = api.user?.text("workspace_id").orEmpty()
        if (!loggedIn || currentPage != "我的" || workspace.isEmpty() ||
            !foregroundAuth.ownsLogin(scope) || !api.isCurrent(scope)) return
        providerUsageDialog?.dismiss()
        val panel = linear().apply { setPadding(dp(22), dp(6), dp(22), dp(10)) }
        panel.description("按工作区统计调用尝试次数。")
        val content = linear().apply { accessibilityLiveRegion = View.ACCESSIBILITY_LIVE_REGION_POLITE }
        panel.addView(content)
        val dialog = AlertDialog.Builder(this).setTitle("今日服务调用")
            .setView(ScrollView(this).apply { addView(panel) })
            .setPositiveButton("关闭", null).setNeutralButton("刷新", null).create()
        val open = AtomicBoolean(true)
        fun showing() = providerUsageDialog === dialog && dialog.isShowing && !isDestroyed && loggedIn &&
            currentPage == "我的" && foregroundAuth.foregroundVisit == visit && foregroundAuth.ownsLogin(scope)
        fun isCurrent() = showing() && api.isCurrent(scope) && api.user?.text("workspace_id") == workspace

        dialog.setOnDismissListener {
            open.set(false)
            if (providerUsageDialog === dialog) providerUsageDialog = null
        }
        dialog.setOnShowListener {
            val refresh = dialog.getButton(AlertDialog.BUTTON_NEUTRAL)
            fun load() {
                if (!isCurrent()) {
                    dialog.dismiss()
                    return
                }
                refresh.isEnabled = false
                content.removeAllViews()
                content.description("正在读取调用量…")
                commentJobs.execute {
                    val result = runCatching {
                        val data = api.call("GET", "provider-usage", expectedScope = scope,
                            canSend = { open.get() && foregroundAuth.foregroundVisit == visit }).data
                        val minimax = data.optJSONObject("minimax")?.providerUsageCount()
                        val deepseek = data.optJSONObject("deepseek")?.providerUsageCount()
                        if (minimax == null || deepseek == null) throw IOException("调用量不可用")
                        providerUsageLines(workspace, ProviderUsageSnapshot(data.text("workspace_id"),
                            data.text("business_day"), data.text("as_of"), data.text("reset_at"), minimax, deepseek,
                            data.optLong("comment_count", -1).takeIf { it >= 0 }))
                            ?: throw IOException("调用量不可用")
                    }
                    main.post {
                        if (!showing()) return@post
                        val error = result.exceptionOrNull() as? ApiError
                        if (foregroundAuth.confirmRevocation(scope, error?.status, api.loginScope) &&
                            applyForegroundRevocation()) return@post
                        if (!isCurrent()) {
                            dialog.dismiss()
                            return@post
                        }
                        refresh.isEnabled = true
                        content.removeAllViews()
                        result.onSuccess { lines -> lines.forEach { content.description(it) } }.onFailure {
                            val message = if (error?.status in listOf(404, 405)) "当前服务暂未提供调用量查询。"
                                else "暂时无法读取调用量，请刷新重试。"
                            content.description(message).setTextColor(ERROR)
                        }
                    }
                }
            }
            refresh.setOnClickListener { load() }
            load()
        }
        providerUsageDialog = dialog
        dialog.show()
    }

    private fun showInstallationManager(scope: LoginScope) {
        if (busy || !loggedIn || currentPage != "我的" || !foregroundAuth.ownsLogin(scope) || !api.isCurrent(scope)) return
        installationDialog?.dismiss()
        val panel = linear().apply { setPadding(dp(22), dp(6), dp(22), dp(10)) }
        val content = linear().apply { accessibilityLiveRegion = View.ACCESSIBILITY_LIVE_REGION_POLITE }
        panel.addView(content)
        val dialog = AlertDialog.Builder(this).setTitle("设备管理")
            .setView(ScrollView(this).apply { addView(panel) })
            .setPositiveButton("关闭", null).setNeutralButton("刷新", null).create()
        val open = AtomicBoolean(true)
        fun showing() = installationDialog === dialog && dialog.isShowing && !isDestroyed && loggedIn &&
            currentPage == "我的" && foregroundAuth.ownsLogin(scope) && api.isCurrent(scope)
        dialog.setOnDismissListener {
            open.set(false)
            if (installationDialog === dialog) installationDialog = null
        }
        dialog.setOnShowListener {
            val refresh = dialog.getButton(AlertDialog.BUTTON_NEUTRAL)
            fun load() {
                if (!showing()) return
                refresh.isEnabled = false
                content.removeAllViews()
                content.description("正在读取已绑定设备…")
                commentJobs.execute {
                    val result = runCatching { api.call("GET", "app/installations?include_last_online=true", expectedScope = scope,
                        canSend = open::get).data }
                    main.post {
                        if (!showing()) return@post
                        refresh.isEnabled = true
                        content.removeAllViews()
                        result.onSuccess { data ->
                            val items = data.optJSONArray("items")
                            if (items == null || items.length() == 0) {
                                content.description("暂无已绑定设备。")
                            } else for (index in 0 until items.length()) {
                                val item = items.optJSONObject(index) ?: continue
                                val id = item.text("id")
                                val status = when (item.text("status")) {
                                    "online" -> "在线"
                                    "revoked" -> "已停用"
                                    else -> "离线"
                                }
                                val usb = if (item.optBoolean("usb_ready")) "USB 音频已就绪" else "USB 音频待核对"
                                val lastOnline = item.text("last_online_at").takeIf(String::isNotEmpty)
                                    ?.let(::diagnosticTime) ?: "暂无记录"
                                content.description("${item.text("label").ifEmpty { "未命名设备" }} · $status\n$usb · 最后在线 $lastOnline")
                                if (id.isNotEmpty() && item.text("status") != "revoked") {
                                    content.action("停用此设备", false) {
                                        confirm("停用设备", "停用后该设备的播放凭据立即失效。") {
                                            revokeInstallation(scope, id, dialog)
                                        }
                                    }
                                }
                            }
                        }.onFailure { error ->
                            content.description((error as? ApiError)?.message ?: "暂时无法读取设备列表，请刷新重试。")
                                .setTextColor(ERROR)
                        }
                    }
                }
            }
            refresh.setOnClickListener { load() }
            load()
        }
        installationDialog = dialog
        dialog.show()
    }

    private fun revokeInstallation(scope: LoginScope, installationId: String, dialog: AlertDialog) {
        if (!api.isCurrent(scope) || !foregroundAuth.ownsLogin(scope)) return
        commentJobs.execute {
            val result = runCatching {
                api.call("POST", "app/installations/$installationId/revoke", json("reason" to "商户在 Android 设备管理中停用"),
                    idempotencyKey = UUID.randomUUID().toString(), expectedScope = scope).data
            }
            main.post {
                if (!dialog.isShowing) return@post
                result.onSuccess {
                    if (installationId == deviceId) {
                        PlaybackService.stop()
                        usb.stop()
                        deviceId = ""
                    }
                    notice = "设备已停用，旧播放凭据已撤销。"
                    dialog.dismiss()
                    render()
                }.onFailure { failure = (it as? ApiError)?.message ?: "设备停用结果待核对，请刷新设备列表。"; render() }
            }
        }
    }

    private fun JSONObject.providerUsageCount(): ProviderUsageCount? {
        fun integer(key: String): Long? = when (val value = opt(key)) {
            is Int -> value.toLong()
            is Long -> value
            else -> null
        }
        val used = integer("used") ?: return null
        val limit = if (has("limit") && isNull("limit")) null else integer("limit") ?: return null
        return ProviderUsageCount(used, limit)
    }

    private fun JSONObject?.qualificationText(): String =
        accountQualificationText(this?.text("status").orEmpty(), this?.text("valid_until").orEmpty())

    private fun showPasswordChange(scope: LoginScope) {
        if (busy || !loggedIn || currentPage != "我的" || !foregroundAuth.ownsLogin(scope) || !api.isCurrent(scope)) return
        passwordDialog?.dismiss()
        val panel = linear().apply { setPadding(dp(22), dp(6), dp(22), dp(10)) }
        panel.description("修改成功后，所有已登录设备都需用新密码重新登录，助播会停止。")
        fun input(label: String) = panel.field(label, "", "", InputType.TYPE_CLASS_TEXT or
            InputType.TYPE_TEXT_VARIATION_PASSWORD).apply {
            isSaveEnabled = false
            importantForAutofill = View.IMPORTANT_FOR_AUTOFILL_NO
        }
        val current = input("当前密码")
        val replacement = input("新密码")
        val confirmation = input("再次输入新密码")
        val message = panel.description("").apply {
            visibility = View.GONE
            accessibilityLiveRegion = View.ACCESSIBILITY_LIVE_REGION_POLITE
            setTextColor(ERROR)
        }
        val dialog = AlertDialog.Builder(this).setTitle("修改密码")
            .setView(ScrollView(this).apply { addView(panel) })
            .setNegativeButton("取消", null).setPositiveButton("确认修改", null).create()
        dialog.setOnDismissListener {
            current.text.clear()
            replacement.text.clear()
            confirmation.text.clear()
            if (passwordDialog === dialog) passwordDialog = null
        }
        dialog.setOnShowListener {
            dialog.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener {
                if (passwordDialog !== dialog || busy || !loggedIn || currentPage != "我的" ||
                    !foregroundAuth.ownsLogin(scope) || !api.isCurrent(scope)) {
                    dialog.dismiss()
                    return@setOnClickListener
                }
                val oldValue = current.text.toString()
                val newValue = replacement.text.toString()
                val problem = passwordChangeInputProblem(oldValue, newValue, confirmation.text.toString())
                if (problem != null) {
                    message.text = problem
                    message.visibility = View.VISIBLE
                    return@setOnClickListener
                }
                dialog.dismiss()
                submitPasswordChange(scope, oldValue, newValue)
            }
        }
        passwordDialog = dialog
        dialog.show()
    }

    private fun submitPasswordChange(scope: LoginScope, current: String, replacement: String) {
        submit({
            try {
                api.changePassword(scope, current, replacement)
                PasswordChangeAttempt(null, loginEnded = true)
            } catch (error: IOException) {
                val apiError = error as? ApiError
                val outcome = passwordChangeFailure(apiError?.status, apiError?.code.orEmpty())
                val ended = if (outcome.checkLogin) {
                    val verification = runCatching { api.call("GET", "me", expectedScope = scope) }.exceptionOrNull()
                    (verification as? ApiError)?.status == 401 || api.loginScope == null && !api.hasCredentials
                } else false
                PasswordChangeAttempt(outcome, ended)
            }
        }) { result ->
            if (result.loginEnded) {
                synchronized(api) {
                    val active = api.loginScope
                    val credentialsRemain = active != null || api.hasCredentials
                    if (foregroundAuth.ownsLogin(scope) && passwordChangeMaySignOut(scope, active, credentialsRemain)) {
                        PlaybackService.stop()
                        usb.stop()
                        if (active === scope) api.clear()
                        signOut()
                        notice = when (result.failure) {
                            null -> "密码已修改，请用新密码重新登录。"
                            PasswordChangeFailure.UNKNOWN -> "修改结果待核对，原登录已失效。请先用新密码尝试登录。"
                            else -> "登录会话已失效，请重新登录后修改密码。"
                        }
                    }
                }
            } else if (foregroundAuth.ownsLogin(scope) && api.isCurrent(scope)) {
                failure = result.failure?.message.orEmpty()
            }
            render()
        }
    }

    private fun openMerchantReports(scope: LoginScope, sessionId: String? = null, taskId: String? = null) {
        if (!loggedIn || isDestroyed || !foregroundAuth.ownsLogin(scope)) return
        val url = api.merchantReportUrl(scope, sessionId, taskId) ?: return
        openMerchantWebPage(url)
    }

    private fun openMerchantWebPage(url: String) {
        try {
            startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(url)).addCategory(Intent.CATEGORY_BROWSABLE))
        } catch (_: ActivityNotFoundException) {
            Toast.makeText(this, "未找到可打开网页的浏览器。", Toast.LENGTH_SHORT).show()
        }
    }

    private fun updateQualificationStatus() {
        val status = qualificationStatus ?: return
        val label = checkedQualification?.takeIf { api.isCurrent(it.first) }?.second ?: api.user.qualificationText()
        if (status.text != label) status.text = label
    }

    private fun hasCheckedLocalScene(): Boolean = !api.installationRevoked && checkedLocalInstallation?.let { (scope, id) ->
        id == deviceId && api.isCurrent(scope) && foregroundAuth.ownsLogin(scope)
    } == true

    private fun needsLocalSceneRestore(): Boolean = !api.installationRevoked && !hasCheckedLocalScene()

    private fun restoreLocalScene() {
        val scope = api.loginScope?.takeIf(foregroundAuth::ownsLogin) ?: return
        val visit = foregroundAuth.foregroundVisit
        if (visit == null || busy) {
            restoreOnForeground = true
            return
        }
        restoreOnForeground = false
        if (api.installationRevoked) {
            clearRevokedLocalScene()
            render()
            return
        }
        val epoch = liveViewEpoch
        val remembered = api.lastSessionId
        val knownDevice = deviceId
        val knownScene = session
        checkedLocalInstallation = null
        restoringLocalScene = true
        currentSceneStatus = currentSceneStatus.awaitingRead()
        playbackRequestedAt = null
        fun canSend() = foregroundAuth.foregroundVisit == visit && api.isCurrent(scope) && liveViewEpoch == epoch
        submit({ runCatching {
            if (!canSend()) throw IOException("页面已离开")
            val id = knownDevice.ifEmpty { api.registerInstallation(scope) }
            val current = api.call("GET", "app/sessions/current?device_id=${URLEncoder.encode(id, "UTF-8")}",
                expectedScope = scope, canSend = ::canSend).data
            if (current.length() != 0 && !sceneIdentity(current).occupiesDevice(id)) {
                throw IOException("本机场次响应无法核对")
            }
            val local = chooseRestoredScene(id, current, remembered, ::sceneIdentity) { previousId ->
                try {
                    api.call("GET", "app/sessions/${URLEncoder.encode(previousId, "UTF-8")}",
                        expectedScope = scope, canSend = ::canSend).data
                } catch (error: ApiError) {
                    if (error.status == 404) null else throw error
                }
            }
            id to local
        } }) { result ->
            restoringLocalScene = false
            if (handleSharedReadRevocation(scope, result.exceptionOrNull()) || applyForegroundRevocation()) return@submit
            if (!api.isCurrent(scope) || !foregroundAuth.ownsLogin(scope)) {
                render()
                return@submit
            }
            if (api.installationRevoked) {
                clearRevokedLocalScene()
                render()
                return@submit
            }
            if (deviceId != knownDevice || session !== knownScene || api.lastSessionId != remembered) {
                render()
                return@submit
            }
            if (foregroundAuth.foregroundVisit != visit || liveViewEpoch != epoch) {
                restoreOnForeground = true
                render()
                return@submit
            }
            val (id, local) = result.getOrElse {
                markSceneReadFailed()
                handleError(it)
                render()
                return@submit
            }
            deviceId = id
            if (local != null) {
                if (!acceptSession(local)) {
                    markSceneReadFailed()
                    render()
                    return@submit
                }
            } else if (session != null) releaseLocalScene("未找到此设备的场次，已清除本机记录。")
            else api.lastSessionId = ""
            checkedLocalInstallation = scope to id
            render()
        }
    }

    private fun readLatestSettings(scope: LoginScope, canSend: (() -> Boolean)? = null): ApiReply =
        api.call("GET", "settings", expectedScope = scope, canSend = canSend).takeUnless { it.etag.isNullOrBlank() }
            ?: throw IOException("共享设置版本缺失")

    private fun readRoomConfiguration(scope: LoginScope, canSend: (() -> Boolean)? = null): RoomConfigurationRead<ApiReply, JSONObject> =
        readRoomConfigurationParts(
            readSettings = { readLatestSettings(scope, canSend) },
            readRooms = { collection("rooms", scope, canSend).filter { it.optBoolean("authorized") } },
            abort = { it is ApiError && (it.status == 401 || it.status == 403 && !api.hasCredentials) },
        )

    private fun LinearLayout.showRoomConfigurationStatus() {
        if (roomsReadFailed) description("直播间授权暂未更新，请同步共享配置。")
        if (settingsReadFailed || config?.etag == null) {
            description("共享设置暂未更新。")
            action("读取最新设置", false) { refreshSettings() }
        }
    }

    private fun refreshSettings() {
        val scope = api.loginScope?.takeIf(foregroundAuth::ownsLogin) ?: return
        val visit = foregroundAuth.foregroundVisit ?: return
        fun canSend() = api.isCurrent(scope) && foregroundAuth.foregroundVisit == visit
        submit({ runCatching { readLatestSettings(scope, ::canSend) } }) { result ->
            if (handleSharedReadRevocation(scope, result.exceptionOrNull()) || applyForegroundRevocation()) return@submit
            if (canSend() && foregroundAuth.ownsLogin(scope)) {
                settingsReadFailed = result.isFailure
                result.onSuccess {
                    config = it
                    notice = "已读取最新共享设置。请核对后再保存。"
                }.onFailure { failure = "暂时无法读取共享设置，请重试。" }
            }
            render()
        }
    }

    private fun applyRoomConfiguration(snapshot: RoomConfigurationRead<ApiReply, JSONObject>, hasUnboundRoom: Boolean?) {
        settingsReadFailed = snapshot.settings == null
        snapshot.settings?.let { config = it }
        roomsReadFailed = snapshot.rooms == null
        snapshot.rooms?.let { authorized ->
            rooms = authorized
            api.loginScope?.takeIf(foregroundAuth::ownsLogin)?.let { scope ->
                val authorizedIds = authorized.map { it.text("id") }.toSet()
                if (faqScope === scope) faqEditors.forEach { (id, editor) ->
                    if (id in authorizedIds) editor.publishDenied = false
                }
                factRooms.forEach(scope) { if (it.roomId in authorizedIds) it.writeDenied = false }
            }
        }
        if (snapshot.rooms != null || hasUnboundRoom != null) firstRoomAvailable = hasUnboundRoom.takeIf { rooms.isEmpty() }
        if (selectedRoom.isEmpty() || rooms.none { it.text("id") == selectedRoom }) {
            selectedRoom = config?.data?.text("default_room_id").orEmpty().ifEmpty { rooms.firstOrNull()?.text("id").orEmpty() }
        }
    }

    private fun readFirstRoomAvailability(scope: LoginScope, canSend: () -> Boolean): Boolean? = try {
        val rooms = api.call("GET", "rooms/eligible?limit=1", expectedScope = scope, canSend = canSend)
            .data.optJSONArray("items")
            ?: throw IOException("获准直播间响应格式有误")
        when {
            rooms.length() == 0 -> false
            rooms.optJSONObject(0)?.text("room_key").orEmpty().isNotEmpty() -> true
            else -> null
        }
    } catch (error: IOException) {
        if (error is ApiError && error.status == 401) throw error
        null
    }

    private fun reload(expectedScope: LoginScope? = null) {
        val scope = api.loginScope?.takeIf(foregroundAuth::ownsLogin) ?: return
        if (expectedScope != null && expectedScope !== scope) return
        val visit = foregroundAuth.foregroundVisit
        if (visit == null) {
            reloadOnForeground = true
            return
        }
        if (busy) return
        reloadOnForeground = false
        val epoch = liveViewEpoch
        fun canSend() = foregroundAuth.foregroundVisit == visit && api.isCurrent(scope)
        reloadVoiceList()
        reloadFaqList()
        submit({ runCatching {
            val roomSetup = readRoomConfiguration(scope, ::canSend)
            roomSetup to if (roomSetup.rooms?.isEmpty() == true) readFirstRoomAvailability(scope, ::canSend) else null
        } }) { shared ->
            if (handleSharedReadRevocation(scope, shared.exceptionOrNull()) || applyForegroundRevocation()) return@submit
            if (!api.isCurrent(scope) || !foregroundAuth.ownsLogin(scope)) {
                render()
                return@submit
            }
            if (foregroundAuth.foregroundVisit != visit || liveViewEpoch != epoch) {
                reloadOnForeground = true
                return@submit
            }
            shared.onSuccess { (roomSetup, hasUnbound) ->
                applyRoomConfiguration(roomSetup, hasUnbound)
            }.onFailure {
                roomsReadFailed = true
                settingsReadFailed = true
            }
            if (needsLocalSceneRestore()) restoreLocalScene()
            else render()
        }
    }

    private fun handleSharedReadRevocation(scope: LoginScope, error: Throwable?): Boolean {
        if (!foregroundAuth.confirmRevocation(scope, (error as? ApiError)?.status, api.loginScope)) return false
        applyForegroundRevocation()
        return true
    }

    private fun reloadVoiceList() = reloadSharedContent("voice-profiles", voiceRead) { voices = it }

    private fun reloadFaqList() = reloadSharedContent("faq", faqRead) { faqs = it }

    private fun reloadSharedContent(path: String, read: SharedContentRead<LoginScope>, apply: (List<JSONObject>) -> Unit) {
        val scope = api.loginScope?.takeIf(foregroundAuth::ownsLogin) ?: return
        val visit = foregroundAuth.foregroundVisit ?: return
        val request = read.begin(scope, visit) ?: return
        fun canSend() = read.canSend(request, api.loginScope, foregroundAuth.foregroundVisit)
        sharedContentJobs.execute {
            val result = runCatching { collection(path, scope, ::canSend) }
            main.post {
                if (isDestroyed || handleSharedReadRevocation(scope, result.exceptionOrNull()) ||
                    applyForegroundRevocation()) return@post
                if (!foregroundAuth.ownsLogin(scope) ||
                    !read.finish(request, api.loginScope, foregroundAuth.foregroundVisit, result.isSuccess)) return@post
                result.onSuccess(apply)
                if (!busy && currentPage in listOf("回复", "我的")) render()
            }
        }
    }

    private fun LinearLayout.sharedContentReadStatus(name: String, read: SharedContentRead<LoginScope>, retry: () -> Unit) {
        val state = read.state
        description(when (state) {
            SharedContentReadState.CURRENT -> return
            SharedContentReadState.LOADING -> if (read.hasSnapshot) "正在同步$name，显示上次读取结果。" else "正在同步$name…"
            SharedContentReadState.STALE -> "${name}暂未更新，显示上次读取结果。"
            SharedContentReadState.UNAVAILABLE -> "暂时无法读取$name。"
            SharedContentReadState.NOT_LOADED -> "${name}尚未同步。"
        })
        if (state != SharedContentReadState.LOADING) action("同步$name", false) {
            if (!busy && currentPage == "回复") {
                retry()
                render()
            }
        }
    }

    private fun collection(path: String, scope: LoginScope? = null, canSend: (() -> Boolean)? = null): List<JSONObject> {
        val items = mutableListOf<JSONObject>()
        var cursor = ""
        do {
            val requestPath = if (cursor.isEmpty()) path else
                "$path${if ('?' in path) "&" else "?"}cursor=${URLEncoder.encode(cursor, "UTF-8")}"
            val data = api.call("GET", requestPath, expectedScope = scope, canSend = canSend).data
            val list = data.optJSONArray("items") ?: throw IOException("服务端列表响应格式有误")
            items += (0 until list.length()).mapNotNull(list::optJSONObject)
            val next = data.text("next_cursor")
            if (next.isNotEmpty() && next == cursor) throw IOException("服务端分页游标没有更新")
            cursor = next
        } while (cursor.isNotEmpty())
        return items
    }

    private fun updateSettings(key: String, value: String) {
        val scope = api.loginScope?.takeIf(foregroundAuth::ownsLogin) ?: return
        val etag = config?.etag
        if (etag == null) {
            failure = "请先点「读取最新设置」，核对当前设置后再保存。"
            render()
            return
        }
        submit({ runCatching {
            try {
                api.call("PATCH", "settings", json(key to value), etag = etag, expectedScope = scope)
            } catch (error: ApiError) {
                val rejectedVoice = value.takeIf {
                    key == "voice_profile_id" && error.status == 422 && error.code == "voice_unavailable"
                }
                if (error.status != 412 && rejectedVoice == null) throw error
                val latest = try {
                    readLatestSettings(scope)
                } catch (readError: IOException) {
                    if (readError is ApiError && (readError.status == 401 ||
                            readError.status == 403 && !api.hasCredentials)) throw readError
                    null
                }
                throw SettingsWriteConflict(key, rejectedVoice, latest)
            }
        } }) { result ->
            if (handleSharedReadRevocation(scope, result.exceptionOrNull()) || applyForegroundRevocation()) return@submit
            if (api.isCurrent(scope) && foregroundAuth.ownsLogin(scope)) {
                result.onSuccess {
                    config = it
                    settingsReadFailed = false
                    if (key == "reply_model_mode") pendingModelMode = null
                    notice = "共享配置已保存"
                }.onFailure { error ->
                    if (error is SettingsWriteConflict) applySettingsConflict(error) else handleError(error)
                }
            }
            render()
        }
    }

    private fun applySettingsConflict(conflict: SettingsWriteConflict) {
        settingsReadFailed = conflict.latest == null
        if (conflict.latest != null) config = conflict.latest
        else if (conflict.rejectedVoiceId == null) config = config?.copy(etag = null)
        val field = when (conflict.key) {
            "voice_profile_id" -> {
                voiceRead.markStale()
                conflict.rejectedVoiceId?.let { id ->
                    voices = voices.filterNot { it.text("id") == id }
                    if (selectedPreviewVoice == id) choosePreviewVoice("")
                }
                if (foregroundAuth.foregroundVisit == null) reloadSharedContentOnForeground = true
                else reloadVoiceList()
                "默认音色"
            }
            "default_room_id" -> "默认房间"
            else -> "模型模式"
        }
        val reason = if (conflict.rejectedVoiceId == null) "共享设置已从其他端更新，本次${field}尚未保存。"
            else "所选音色已不可用。"
        val next = if (conflict.latest == null) "暂时无法读取最新版本。请点「读取最新设置」，核对后再保存。"
            else "已读取最新版本。请核对当前设置与所选内容后，再手动保存。"
        failure = reason + next
    }

    private fun faqEditorIsCurrent(scope: LoginScope, target: FaqRoomTarget, editor: FaqEditor): Boolean =
        api.isCurrent(scope) && foregroundAuth.ownsLogin(scope) && faqScope === scope &&
            faqRoom?.id == target.id && faqEditors[target.id] === editor

    private fun checkedRoomFaq(result: ApiReply, target: FaqRoomTarget, expectedId: String = ""): ApiReply {
        val id = result.data.text("id")
        if (!faqRoomMatches(target.id, result.data.text("room_id")) || id.isEmpty() ||
            expectedId.isNotEmpty() && id != expectedId) throw IOException("服务器返回的问答与当前房间不一致。")
        return result
    }

    private fun applyRoomFaq(editor: FaqEditor, reply: ApiReply, keepInput: Boolean) {
        val id = reply.data.text("id")
        editor.id = id
        editor.draft = editor.draft.withServerVersion(reply.data.text("question"), reply.data.text("answer"), reply.etag, keepInput)
        editor.saveKey = null
        editor.withdrawKey = null
        faqRead.discardPending()
        faqs = faqs.filterNot { it.text("id") == id }.plus(reply.data).sortedBy { it.text("id") }
    }

    private fun readRoomFaq(scope: LoginScope, target: FaqRoomTarget, editor: FaqEditor, id: String,
                            keepInput: Boolean = false) {
        if (!faqEditorIsCurrent(scope, target, editor)) return
        submit({
            try {
                checkedRoomFaq(api.call("GET", "faq/$id", expectedScope = scope), target, id)
            } catch (error: IOException) {
                throw FaqRequestFailure(scope, target, editor, error)
            }
        }) { reply ->
            if (faqEditorIsCurrent(scope, target, editor)) {
                applyRoomFaq(editor, reply, keepInput)
                if (keepInput) notice = "已读取最新版本，保留了当前填写。请核对后再操作。"
            }
            render()
        }
    }

    private fun saveFaq(scope: LoginScope, target: FaqRoomTarget, editor: FaqEditor, input: FaqDraft, publish: Boolean) {
        if (!faqEditorIsCurrent(scope, target, editor)) return
        if (editor.publishDenied || rooms.none { faqRoomMatches(target.id, it.text("id")) }) {
            failure = "该直播间授权当前不可用，已保留填写内容。"
            render()
            return
        }
        val id = editor.id
        val key = editor.saveKey ?: UUID.randomUUID().toString().also { editor.saveKey = it }
        submit({
            var saved: ApiReply? = null
            try {
                val body = json("question" to input.question.trim(), "answer" to input.answer.trim())
                val result = if (id.isEmpty()) {
                    body.put("room_id", target.id)
                    api.call("POST", "faq", body, idempotencyKey = key, expectedScope = scope)
                } else {
                    api.call("PATCH", "faq/$id", body,
                        etag = input.etag ?: throw IOException("请先打开问答以读取版本"), expectedScope = scope)
                }
                val recorded = checkedRoomFaq(result, target, id)
                saved = recorded
                val savedId = recorded.data.text("id")
                val current = if (recorded.etag != null) recorded
                    else checkedRoomFaq(api.call("GET", "faq/$savedId", expectedScope = scope), target, savedId)
                saved = current
                if (publish) {
                    checkedRoomFaq(api.call("POST", "faq/$savedId/publish", json(), etag = current.etag
                        ?: throw IOException("服务器未返回问答版本"), idempotencyKey = key, expectedScope = scope), target, savedId)
                } else current
            } catch (error: IOException) {
                throw FaqRequestFailure(scope, target, editor, error, saved)
            }
        }) { reply ->
            if (faqEditorIsCurrent(scope, target, editor)) {
                applyRoomFaq(editor, reply, keepInput = true)
                notice = if (publish) "问答已发布并同步" else "问答草稿已保存。现有发布版本继续使用。"
            }
            render()
        }
    }

    private fun withdrawFaq(scope: LoginScope, target: FaqRoomTarget, editor: FaqEditor, id: String, etag: String) {
        if (editor.id != id || editor.draft.etag != etag || !faqEditorIsCurrent(scope, target, editor)) return
        val signature = "$id:$etag"
        val key = editor.withdrawKey?.takeIf { it.signature == signature }?.value
            ?: UUID.randomUUID().toString().also { editor.withdrawKey = ActionKey(signature, it) }
        submit({
            try {
                checkedRoomFaq(api.call("POST", "faq/$id/withdraw", json(), etag = etag,
                    idempotencyKey = key, expectedScope = scope), target, id)
            } catch (error: IOException) {
                throw FaqRequestFailure(scope, target, editor, error)
            }
        }) { result ->
            if (faqEditorIsCurrent(scope, target, editor)) {
                applyRoomFaq(editor, result, keepInput = true)
                notice = "已撤回发布，草稿和当前填写已保留。"
            }
            render()
        }
    }

    private fun requestDeviceConnection(requireVerifiedUsb: Boolean = true) {
        if (!loggedIn || currentPage != "设备" || busy || deviceChannelOpen() ||
            requireVerifiedUsb && !verifiedUsb() || showRevokedInstallation()) return
        val scope = api.loginScope?.takeIf(foregroundAuth::ownsLogin) ?: return
        val visit = foregroundAuth.foregroundVisit ?: return
        val request = DeviceConnectionRequest(scope, visit, PlaybackStatus.stopVersion.get(), requireVerifiedUsb)
        deviceConnectionRequest = request
        if (Build.VERSION.SDK_INT >= 33 && checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS)
            != PackageManager.PERMISSION_GRANTED) {
            updateStatus()
            requestPermissions(arrayOf(Manifest.permission.POST_NOTIFICATIONS), NOTIFICATION_PERMISSION)
        } else connectDevice(request)
    }

    private fun deviceConnectionVisible(request: DeviceConnectionRequest): Boolean =
        loggedIn && currentPage == "设备" && foregroundAuth.foregroundVisit == request.visit &&
            foregroundAuth.ownsLogin(request.scope) && api.isCurrent(request.scope) &&
            request.stopVersion == PlaybackStatus.stopVersion.get()

    private fun connectDevice(request: DeviceConnectionRequest) {
        if (deviceConnectionRequest !== request) return
        if (Build.VERSION.SDK_INT >= 33 &&
            checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) {
            deviceConnectionRequest = null
            failure = "通知权限未开启，无法保证通知栏急停可见。请允许通知后重新连接设备。"
            render()
            return
        }
        if (busy || !deviceConnectionVisible(request) || PlaybackService.channelOpenOrStarting() ||
            request.requireVerifiedUsb && !verifiedUsb() || api.installationRevoked) {
            deviceConnectionRequest = null
            updateStatus()
            return
        }
        submit({ runCatching { api.registerInstallation(request.scope) } }) { response ->
            if (deviceConnectionRequest === request) deviceConnectionRequest = null
            val id = response.getOrElse { error ->
                if (foregroundAuth.ownsLogin(request.scope)) handleError(error)
                render()
                return@submit
            }
            if (!api.isCurrent(request.scope)) {
                render()
                return@submit
            }
            val deviceChanged = deviceId.isNotEmpty() && deviceId != id
            deviceId = id
            val stillVisible = deviceConnectionVisible(request)
            if (!api.installationRevoked && request.stopVersion == PlaybackStatus.stopVersion.get()) {
                if (!stillVisible) {
                    notice = "设备已登记。请返回设备页重新点击「登记设备并连接」。"
                } else if (request.requireVerifiedUsb && !verifiedUsb()) {
                    notice = "设备已登记。USB 回送待验证，完成后请重新连接。"
                } else if (!PlaybackService.channelOpenOrStarting() &&
                    !PlaybackService.start(this, deviceId, request.scope, request.stopVersion)) {
                    failure = "设备通道暂未启动。请在设备页重试。"
                }
            }
            render()
            val phase = session?.text("status").orEmpty()
            if (stillVisible && (deviceChanged || phase.isEmpty() || phase == "ready" ||
                    phase in terminalStates || pendingTransfer != null)) restoreLocalScene()
        }
    }

    private fun addRoom() {
        val scope = api.loginScope?.takeIf(foregroundAuth::ownsLogin) ?: return
        if (busy || currentPage != "直播" || foregroundAuth.foregroundVisit == null) return
        roomDialog?.dismiss()
        val form = linear().apply { setPadding(dp(24), dp(6), dp(24), dp(12)) }
        val state = form.description("")
        val picker = form.selector(emptyList(), 0)
        val details = form.description("")
        val alias = form.field("直播间名称（选填）", "", "留空使用直播间标识")
        val dialog = AlertDialog.Builder(this).setTitle("添加获准直播间").setView(form)
            .setNegativeButton("返回", null).setNeutralButton("刷新授权", null)
            .setPositiveButton("添加", null).create()
        var eligible = emptyList<JSONObject>()
        var pickerOffset = 0
        var previousChoice: String? = null
        var addAsDefault = false
        var pending = false
        var requestKey: ActionKey? = null
        fun chosenRoom() = eligible.getOrNull(picker.selectedItemPosition - pickerOffset)
        fun showingCurrentDialog() = roomDialog === dialog && dialog.isShowing && !isDestroyed && loggedIn &&
            currentPage == "直播" && foregroundAuth.ownsLogin(scope)

        fun showSelection() {
            val room = chosenRoom()
            details.text = room?.let {
                val capability = if (it.optBoolean("allow_playback")) "可值守播报" else "仅影子观察"
                val expiry = it.text("valid_until")
                if (expiry.isEmpty()) return@let capability
                val localExpiry = runCatching {
                    FACT_LOCAL_TIME.format(OffsetDateTime.parse(expiry).atZoneSameInstant(ZoneId.systemDefault()))
                }.getOrDefault(expiry)
                "$capability · 授权有效至 $localExpiry"
            }.orEmpty()
            picker.visibility = if (eligible.isEmpty()) View.GONE else View.VISIBLE
            picker.isEnabled = !pending && eligible.isNotEmpty()
            alias.isEnabled = !pending && room != null
            dialog.getButton(AlertDialog.BUTTON_POSITIVE).apply {
                text = if (addAsDefault) "添加并设为默认" else "添加"
                isEnabled = !pending && room != null
            }
            dialog.getButton(AlertDialog.BUTTON_NEUTRAL).isEnabled = !pending
        }

        fun showRoomError(error: Throwable): Boolean {
            if ((api.isCurrent(scope) || api.loginScope == null) && error is ApiError &&
                (error.status == 401 || error.status == 403 && !api.hasCredentials)) {
                dialog.dismiss()
                handleError(error)
                render()
                return true
            }
            return false
        }

        fun loadEligible(staleMessage: String = "") {
            if (!showingCurrentDialog() || !api.isCurrent(scope)) return
            val previous = chosenRoom()?.text("room_key") ?: previousChoice
            previousChoice = previous
            pending = true
            state.text = "正在读取获准直播间…"
            showSelection()
            jobs.execute {
                val shared = runCatching { readRoomConfiguration(scope) }
                val result = shared.mapCatching { collection("rooms/eligible", scope).filter { it.text("room_key").isNotEmpty() } }
                main.post {
                    if (!showingCurrentDialog()) return@post
                    val error = shared.exceptionOrNull() ?: result.exceptionOrNull()
                    if (error != null && showRoomError(error)) return@post
                    if (!api.isCurrent(scope)) {
                        dialog.dismiss()
                        return@post
                    }
                    pending = false
                    val hasUnbound = result.getOrNull()?.isNotEmpty()
                    val settings = shared.getOrNull()
                    if (settings != null) applyRoomConfiguration(settings, hasUnbound)
                    else if (rooms.isEmpty()) firstRoomAvailable = hasUnbound
                    addAsDefault = settings?.settings?.data?.let {
                        it.has("default_room_id") && it.isNull("default_room_id")
                    } == true
                    result.onSuccess { available ->
                        eligible = available
                        val keys = available.map { it.text("room_key") }
                        val selected = eligibleRoomChoice(keys, previous)
                        pickerOffset = if (keys.size > 1 || keys.isNotEmpty() && selected == null) 1 else 0
                        val shown = if (pickerOffset == 1) listOf("请选择直播间") + keys else keys
                        picker.adapter = ArrayAdapter(this, android.R.layout.simple_spinner_dropdown_item,
                            shown)
                        if (shown.isNotEmpty()) picker.setSelection(((selected ?: -1) + pickerOffset).coerceAtLeast(0))
                        val hint = if (available.isEmpty()) "暂无待添加的获准直播间。需新增时请联系管理员授权。" else "选择一个获准的直播间。"
                        state.text = listOf(staleMessage, hint).filter(String::isNotEmpty).joinToString("\n")
                    }.onFailure {
                        eligible = emptyList()
                        picker.adapter = null
                        state.text = listOf(staleMessage, "无法读取获准直播间，请点击刷新授权。").filter(String::isNotEmpty).joinToString("\n")
                    }
                    showSelection()
                    render()
                }
            }
        }

        dialog.setOnShowListener {
            picker.onItemSelectedListener = object : AdapterView.OnItemSelectedListener {
                override fun onItemSelected(parent: AdapterView<*>?, view: View?, position: Int, id: Long) = showSelection()
                override fun onNothingSelected(parent: AdapterView<*>?) = showSelection()
            }
            dialog.getButton(AlertDialog.BUTTON_NEUTRAL).setOnClickListener { loadEligible() }
            dialog.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener {
                if (pending || !showingCurrentDialog() || !api.isCurrent(scope)) return@setOnClickListener
                val roomKey = chosenRoom()?.text("room_key") ?: return@setOnClickListener
                val label = alias.text.toString().trim().ifEmpty { roomKey }
                if (label.codePointCount(0, label.length) > 100) {
                    alias.error = "直播间名称最多 100 字"
                    return@setOnClickListener
                }
                val payload = json("room_key" to roomKey, "label" to label).apply {
                    if (addAsDefault) put("prefer_as_default", true)
                }
                val signature = payload.toString()
                val key = requestKey?.takeIf { it.signature == signature }?.value
                    ?: UUID.randomUUID().toString().also { requestKey = ActionKey(signature, it) }
                pending = true
                dialog.setCancelable(false)
                dialog.getButton(AlertDialog.BUTTON_NEGATIVE).isEnabled = false
                state.text = "正在添加直播间…"
                showSelection()
                jobs.execute {
                    val result = runCatching {
                        api.call("POST", "rooms", payload, idempotencyKey = key, expectedScope = scope)
                    }
                    main.post {
                        if (!showingCurrentDialog()) return@post
                        val error = result.exceptionOrNull()
                        if (error != null && showRoomError(error)) return@post
                        if (!api.isCurrent(scope)) {
                            dialog.dismiss()
                            return@post
                        }
                        pending = false
                        result.onSuccess {
                            dialog.dismiss()
                            reload(scope)
                        }.onFailure { error ->
                            dialog.setCancelable(true)
                            dialog.getButton(AlertDialog.BUTTON_NEGATIVE).isEnabled = true
                            if (error is ApiError && error.status in listOf(403, 409)) {
                                loadEligible(error.message.orEmpty().ifEmpty { "房间授权已更新。" })
                            } else {
                                state.text = error.message ?: "添加失败，请重试。"
                                showSelection()
                            }
                        }
                    }
                }
            }
            loadEligible()
        }
        dialog.setOnDismissListener { if (roomDialog === dialog) roomDialog = null }
        roomDialog = dialog
        dialog.show()
    }

    private fun verifyUsbLoopback() {
        if (busy || !loopbackPageVisible() || foregroundAuth.foregroundVisit == null ||
            checkSelfPermission(Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED) return
        if (deviceChannelOpen()) {
            failure = "请先关闭设备通道，并确认抖音已释放麦克风后再验证。"
            render()
            return
        }
        val selected = usb.route()
        val stopVersion = PlaybackStatus.stopVersion.get()
        val attempt = VerifiedRoute.begin(selected)
        loopbackAttempt = attempt
        fun stillValid() = VerifiedRoute.isPending(attempt) && !PlaybackStatus.running &&
            PlaybackStatus.stopVersion.get() == stopVersion

        submit({ runCatching { usb.verifyLoopback(selected, ::stillValid) } }) { result ->
            if (loopbackAttempt === attempt) {
                loopbackAttempt = null
                val current = stillValid()
                if (current && result.isSuccess && VerifiedRoute.complete(attempt, usb.route())) {
                    notice = "已用同一部手机验证 USB 播放和麦克风回送。直播观众端仍需独立收听确认。"
                } else {
                    VerifiedRoute.cancel(attempt)
                    val error = result.exceptionOrNull()
                    if (current && error != null) handleError(error)
                    else failure = "回送测试已取消或 USB 路由已更换，请重新验证。"
                }
            }
            render()
        }
    }

    private fun cancelLoopback() {
        loopbackPermission.cancel()
        val attempt = loopbackAttempt ?: return
        loopbackAttempt = null
        VerifiedRoute.cancel(attempt)
        usb.stop()
    }

    private fun canTransferToLocalDevice(): Boolean {
        if (!loggedIn || currentPage != "直播" || foregroundAuth.foregroundVisit == null || busy ||
            showRevokedInstallation()) return false
        val phase = session?.text("status").orEmpty()
        failure = when {
            phase.isNotEmpty() && phase != "ready" && phase !in terminalStates -> "请先结束本机当前助播。"
            deviceId.isEmpty() || !PlaybackStatus.connected || !verifiedUsb() -> "请先在设备页验证 USB 回送并连接本机设备通道。"
            else -> return true
        }
        render()
        return false
    }

    private fun deviceTransferVisit(scope: LoginScope): DeviceTransferVisit<LoginScope>? {
        val visit = foregroundAuth.foregroundVisit ?: return null
        if (!api.isCurrent(scope) || !foregroundAuth.ownsLogin(scope)) return null
        return DeviceTransferVisit(scope, deviceId, visit, liveViewEpoch, PlaybackStatus.captureApproval(attended = true))
    }

    private fun isDeviceTransferVisitCurrent(visit: DeviceTransferVisit<LoginScope>): Boolean =
        !isDestroyed && loggedIn && currentPage == "直播" && foregroundAuth.ownsLogin(visit.scope) &&
            visit.matches(api.loginScope, deviceId, foregroundAuth.foregroundVisit, liveViewEpoch,
                PlaybackStatus.captureApproval(attended = true))

    private fun loadTransferChoices() {
        if (!canTransferToLocalDevice()) return
        val scope = api.loginScope ?: return
        val visit = deviceTransferVisit(scope) ?: return
        val localId = visit.deviceId
        val encoded = URLEncoder.encode(localId, "UTF-8")
        submit({ runCatching {
            val data = api.call("GET", "app/sessions/transferable?device_id=$encoded", expectedScope = scope,
                canSend = { visit.matches(api.loginScope, localId, foregroundAuth.foregroundVisit, liveViewEpoch,
                    PlaybackStatus.captureApproval(attended = true)) }).data
            val items = data.optJSONArray("items") ?: throw IOException("无法读取可接手场次")
            (0 until items.length()).mapNotNull(items::optJSONObject).filter {
                it.text("id").isNotEmpty() && it.text("device_id").isNotEmpty() && it.text("device_id") != localId &&
                    it.text("mode") == "attended" && it.text("status") in setOf("active", "paused") && it.optLong("generation", -1) >= 0
            }
        } }) { result ->
            if (handleSharedReadRevocation(scope, result.exceptionOrNull())) return@submit
            if (!isDeviceTransferVisitCurrent(visit)) {
                render()
                return@submit
            }
            val candidates = result.getOrElse {
                handleError(it)
                render()
                return@submit
            }
            if (candidates.isEmpty()) notice = "当前没有可由本机接手的助播场次。"
            render()
            if (candidates.isEmpty()) return@submit
            val labels = candidates.map {
                val phase = if (it.text("status") == "paused") "已暂停" else "助播中"
                "${it.text("room_label").ifEmpty { it.text("room_id") }} · $phase · 设备 ${it.text("device_id").takeLast(8)}"
            }
            val picker = AlertDialog.Builder(this).setTitle("选择要接手的场次")
                .setItems(labels.toTypedArray()) { window, index ->
                    if (transferDialog !== window || !isDeviceTransferVisitCurrent(visit)) return@setItems
                    val choice = candidates[index]
                    confirmTransfer(DeviceTransferRequest(choice.text("id"), choice.text("room_label"), localId,
                        choice.optLong("generation"), UUID.randomUUID().toString(), scope))
                }.setNegativeButton("返回", null).create()
            showTransferDialog(picker)
        }
    }

    private fun showTransferDialog(dialog: AlertDialog) {
        transferDialog?.dismiss()
        dialog.setOnDismissListener { if (transferDialog === dialog) transferDialog = null }
        transferDialog = dialog
        dialog.show()
    }

    private fun confirmTransfer(intent: DeviceTransferRequest, retry: Boolean = false) {
        if (intent.deviceId != deviceId || !canTransferToLocalDevice()) return
        val visit = deviceTransferVisit(intent.scope) ?: return
        val room = intent.roomLabel.ifEmpty { "所选直播间" }
        val title = if (retry) "核对上次换机结果" else "接手 $room"
        val explanation = if (retry) "将按上次确认的场次和本机核对结果。若上次尚未提交，本次会接手场次。" else "本机接手后，场次将保持暂停，需手动恢复。"
        showTransferDialog(AlertDialog.Builder(this).setTitle(title)
            .setMessage("$explanation 请确认旧设备已停止送音或断开。")
            .setNegativeButton("返回", null).setPositiveButton("确认") { window, _ ->
                if (transferDialog === window) sendTransfer(intent, visit)
            }.create())
    }

    private fun sendTransfer(intent: DeviceTransferRequest, visit: DeviceTransferVisit<LoginScope>) {
        if (!isDeviceTransferVisitCurrent(visit) || !canTransferToLocalDevice()) return
        if (pendingTransfer != null && pendingTransfer != intent) return
        pendingTransfer = intent
        transferInFlight = true
        submit({
            runCatching {
                api.call("POST", "app/sessions/${intent.sceneId}/device-transfer",
                    json("device_id" to intent.deviceId, "expected_generation" to intent.generation),
                    idempotencyKey = intent.key, expectedScope = intent.scope).data
            }
        }) { response ->
            transferInFlight = false
            if (handleSharedReadRevocation(intent.scope, response.exceptionOrNull())) return@submit
            if (!api.isCurrent(intent.scope) || !foregroundAuth.ownsLogin(intent.scope) ||
                deviceId != intent.deviceId || pendingTransfer !== intent) {
                render()
                return@submit
            }
            response.onSuccess { updated ->
                val bound = sceneUsesLocalDevice(deviceId, updated.text("device_id"))
                if (updated.text("id") != intent.sceneId || updated.text("device_id").isEmpty()) {
                    failure = "暂未确认换机结果，请再次核对。"
                } else {
                    pendingTransfer = null
                    if (bound) PlaybackService.disarm()
                    if (bound && acceptSession(updated)) {
                        notice = if (updated.text("status") == "paused") "已接手。本机保持停声，请在保护期结束后手动恢复。"
                            else "已核对换机结果。"
                    } else {
                        failure = "该场次已改由其他设备控制，请重新读取可接手场次。"
                    }
                }
            }.onFailure { error ->
                if (error is ApiError && error.status in 400..499 && error.status != 408) {
                    pendingTransfer = null
                    handleError(error)
                    if (error.status == 409) failure = "${error.message.orEmpty()} 请重新读取可接手场次。".trim()
                } else {
                    failure = "暂未确认换机结果，请使用「核对上次换机结果」。"
                }
            }
            render()
        }
    }

    private fun awaitingDeviceTransfer(live: JSONObject): Boolean = deviceTransferWaiting(
        live.text("transfer_ready_at"), live.optJSONObject("playback")?.text("as_of").orEmpty()
    )

    private fun startOrResume(live: JSONObject, action: String) {
        if (showRevokedInstallation()) return
        val deviceProblem = startDeviceProblem(live.text("mode") == "attended")
        failure = when {
            action == "start" && !hasCheckedLocalScene() -> "请先重新核对本机场次，再启动助播。"
            pendingTransfer != null -> "请先核对上次换机结果。"
            action == "resume" && awaitingDeviceTransfer(live) -> TRANSFER_WAIT_MESSAGE
            deviceProblem != null -> deviceProblem
            else -> {
                issue(action, armAfter = true)
                return
            }
        }
        render()
    }

    private fun createAndStart(room: String, mode: String, narrationEnabled: Boolean) {
        if (showRevokedInstallation()) return
        if (!hasCheckedLocalScene()) {
            failure = "请先重新核对本机场次，再准备新场次。"
            render()
            return
        }
        val scope = api.loginScope?.takeIf(foregroundAuth::ownsLogin) ?: return
        if (pendingTransfer != null) {
            failure = "请先核对上次换机结果。"
            render()
            return
        }
        val knownDevice = deviceId
        val preparedRoom = temporaryLiveRoom
        val approval = PlaybackStatus.captureApproval(attended = mode == "attended")
        val signature = "$room:$mode:$narrationEnabled"
        val key = createSessionKey?.takeIf { it.signature == signature }?.value
            ?: UUID.randomUUID().toString().also { createSessionKey = ActionKey(signature, it) }
        submit({
            val id = knownDevice.ifEmpty { api.registerInstallation(scope) }
            val created = api.call("POST", "app/sessions",
                json("room_id" to room, "mode" to mode, "device_id" to id, "narration_enabled" to narrationEnabled),
                idempotencyKey = key, expectedScope = scope).data
            id to created
        }) { (id, created) ->
            if (!api.isCurrent(scope) || !foregroundAuth.ownsLogin(scope) || deviceId != knownDevice) {
                render()
                return@submit
            }
            deviceId = id
            val createdRoomId = created.text("room_id")
            val ready = created.text("status") == "ready"
            val matchesPreparation = createdRoomId == room && created.text("mode") == mode &&
                (!ready || created.optBoolean("narration_enabled") == narrationEnabled)
            if (!matchesPreparation || !acceptSession(created)) {
                failure = "未能确认本次准备的本机场次，请重新核对房间后再试。"
                render()
                return@submit
            }
            createSessionKey = null
            selectedNarration = false
            if (sceneIdentity(created).maySendControls()) {
                temporaryLiveRoom = consumeLiveRoomChoice(temporaryLiveRoom, preparedRoom, scope, createdRoomId)
            }
            if (ready && PlaybackStatus.matchesApproval(approval)) startOrResume(created, "start")
            else {
                if (ready) notice = "已保留待启动场次，重新确认后可启动助播。"
                render()
            }
        }
    }

    private fun confirmSceneEnd(shown: JSONObject) {
        val scope = api.loginScope?.takeIf(foregroundAuth::ownsLogin) ?: return
        val visit = foregroundAuth.foregroundVisit ?: return
        val approval = SceneEndConfirmation(scope, visit,
            PlaybackScene(shown.text("id"), shown.optLong("generation", -1L)), shown.text("device_id"),
            PlaybackStatus.stopVersion.get())
        fun visible() = loggedIn && !isDestroyed && currentPage == "直播" && foregroundAuth.foregroundVisit == visit &&
            foregroundAuth.ownsLogin(scope) && api.isCurrent(scope)
        fun current() = !busy && visible() && session?.let {
            approval.matches(api.loginScope, foregroundAuth.foregroundVisit, sceneIdentity(it),
                it.optLong("generation", -1L), deviceId, PlaybackStatus.stopVersion.get())
        } == true
        if (!current()) return
        sceneEndDialog?.dismiss()
        val dialog = AlertDialog.Builder(this).setTitle("结束本场助播")
            .setMessage("系统停止送音。直播仍由抖音端控制。")
            .setNegativeButton("返回", null).setPositiveButton("确认", null).create()
        dialog.setOnDismissListener { if (sceneEndDialog === dialog) sceneEndDialog = null }
        dialog.setOnShowListener {
            dialog.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener {
                if (sceneEndDialog !== dialog || !dialog.isShowing) return@setOnClickListener
                dialog.dismiss()
                if (current()) issue("stop", localStop = true, endConfirmation = approval)
                else if (visible()) {
                    failure = if (busy) "正在处理其他操作，请稍后重新确认结束。"
                        else "场次或设备状态已变化。请核对后重新确认结束。"
                    render()
                }
            }
        }
        sceneEndDialog = dialog
        dialog.show()
    }

    private fun issue(action: String, localStop: Boolean = false, armAfter: Boolean = false,
                      endConfirmation: SceneEndConfirmation<LoginScope>? = null) {
        val scope = api.loginScope ?: return
        val current = session ?: return
        val requested = sceneIdentity(current)
        if (!requested.maySendControls()) return
        val localId = deviceId
        val generation = current.optLong("generation", -1L)
        if (endConfirmation != null && (busy || !endConfirmation.matches(scope, foregroundAuth.foregroundVisit,
                requested, generation, localId, PlaybackStatus.stopVersion.get()))) return
        if (!sceneUsesLocalDevice(localId, requested.deviceId)) {
            releaseLocalScene()
            render()
            return
        }
        val armAttended = armAfter && current.text("mode") == "attended"
        if (localStop || armAttended) {
            PlaybackService.disarm()
            usb.stop()
        }
        val approval = PlaybackStatus.captureApproval(attended = armAttended)
        val canSend: (() -> Boolean)? = if (armAfter) {
            { approval.requireCurrent(PlaybackStatus.stopVersion.get(), PlaybackStatus.connectionVersion.get()) }
        } else null
        val scenePath = "app/sessions/${requested.id}"
        val signature = "${requested.id}:$generation:$action"
        val key = currentActionKey?.takeIf { it.signature == signature }?.value
            ?: UUID.randomUUID().toString().also { currentActionKey = ActionKey(signature, it) }
        submit({
            try {
                api.call("POST", "$scenePath/controls", json("action" to action, "expected_generation" to generation),
                    idempotencyKey = key, expectedScope = scope, canSend = canSend).data
            } catch (error: IOException) {
                val status = (error as? ApiError)?.status
                if (error is ApiError && status == 409) {
                    val latest = if (error.code == "session_controller_changed") JSONObject() else
                        api.call("GET", scenePath, expectedScope = scope).data
                    throw SessionConflict(latest, error.message.orEmpty(), error.code, scope, requested.id)
                }
                if (sceneActivationOutcomeUnknown(action, status)) throw ActivationOutcomeUnknown(scope, requested.id)
                throw error
            }
        }) { result ->
            val currentScene = session
            if (!api.isCurrent(scope) || deviceId != localId || currentScene == null ||
                currentScene.text("id") != requested.id || currentScene.text("device_id") != localId ||
                result.text("id") != requested.id) {
                render()
                return@submit
            }
            currentActionKey = null
            val requestedGenerationIsCurrent = currentScene.optLong("generation", -1L) == generation
            val accepted = acceptSession(result)
            if (accepted) narrationControlNotice(action, result.text("status"), result.opt("narration_enabled") as? Boolean,
                result.text("status_reason_code"))?.let { notice = it }
            val resultGeneration = result.optLong("generation", -1L)
            if (accepted && armAttended && requestedGenerationIsCurrent && api.isCurrent(scope) && deviceId == localId &&
                PlaybackStatus.matchesApproval(approval) &&
                sceneActivationResultMayArm(requested, generation, sceneIdentity(result), resultGeneration,
                    result.text("mode")) &&
                PlaybackStatus.connected && verifiedUsb()) {
                PlaybackService.arm(localId, PlaybackScene(result.text("id"), resultGeneration), approval)
            }
            render()
        }
    }

    private fun acceptSession(value: JSONObject, requestedAt: Long? = null): Boolean {
        val identity = sceneIdentity(value)
        val id = identity.id
        if (id.isEmpty()) {
            playbackRequestedAt = null
            return false
        }
        if (!sceneUsesLocalDevice(deviceId, identity.deviceId)) {
            if (session?.text("id") == id || api.lastSessionId == id) releaseLocalScene()
            return false
        }
        val rememberedId = identity.rememberedId(deviceId) ?: return false
        if (api.installationRevoked) return false
        val changedSession = session?.text("id") != id
        if (!voicePreviewSceneAllowsPlayback(value.text("status"))) cancelVoicePreview("场次状态已变化，试听已停止。")
        if (changedSession) clearComments()
        if (changedSession || session?.text("room_id") != value.text("room_id") ||
            value.text("status") in terminalStates && session?.text("status") !in terminalStates) {
            audioReadinessDialog?.dismiss()
            startReadinessDialog?.dismiss()
        }
        if (changedSession || session?.optLong("generation") != value.optLong("generation")) {
            startReadinessDialog?.dismiss()
            livePlayback = null
            playbackRequestedAt = null
        }
        session = value
        val liveVisible = currentPage == "直播" && foregroundAuth.foregroundVisit != null
        currentSceneStatus = CurrentSceneStatus(Instant.now(),
            if (liveVisible) requestedAt ?: SystemClock.elapsedRealtime() else null)
        if (pendingTransfer?.sceneId == id) pendingTransfer = null
        acceptPlaybackSnapshot(value.optJSONObject("playback"), requestedAt)
        api.lastSessionId = rememberedId
        if (value.text("status") in terminalStates && PlaybackStatus.armed) PlaybackService.stop()
        if (changedSession) refreshComments()
        return true
    }

    private fun sceneIdentity(value: JSONObject) = LocalSceneIdentity(
        value.text("id"), value.text("device_id"), value.text("source"), value.text("status"))

    private fun stopEvidence(value: JSONObject) = sceneStopEvidence(value.text("mode"), value.text("status"),
        value.text("stop_confirmation"), value.text("started_at").isNotEmpty())

    private fun releaseLocalScene(message: String = "场次已由其他设备或登录会话接管，本机已退出场控。") {
        PlaybackService.disarm()
        checkedLocalInstallation = null
        if (failure == ACTIVATION_OUTCOME_UNKNOWN) failure = ""
        session = null
        api.lastSessionId = ""
        livePlayback = null
        playbackRequestedAt = null
        currentSceneStatus = CurrentSceneStatus()
        currentActionKey = null
        createSessionKey = null
        diagnosticDialog?.dismiss()
        audioReadinessDialog?.dismiss()
        startReadinessDialog?.dismiss()
        sceneEndDialog?.dismiss()
        clearComments()
        notice = message
    }

    private fun markSceneReadFailed() {
        currentSceneStatus = currentSceneStatus.failed()
        playbackRequestedAt = null
    }

    private fun acceptPlaybackSnapshot(value: JSONObject?, requestedAt: Long?) {
        val asOf = value?.text("as_of")?.let { runCatching { OffsetDateTime.parse(it).toInstant() }.getOrNull() }
        val pending = value?.optInt("pending_tasks", -1) ?: -1
        val previous = livePlayback?.asOf
        if (value == null || asOf == null || pending < 0 || (previous != null && asOf < previous)) {
            playbackRequestedAt = null
            return
        }
        // An equal timestamp must not refresh an earlier snapshot after a failed or delayed poll.
        if (asOf == previous) return
        livePlayback = LivePlaybackSnapshot(asOf, value.optBoolean("available"), pending,
            value.text("current_task_kind"), value.text("current_task_status"),
            value.text("last_receipt_status"), value.text("last_receipt_at"))
        playbackRequestedAt = requestedAt
    }

    private fun refreshComments(manual: Boolean = false) {
        if (!loggedIn || currentPage != "直播" || isDestroyed || api.installationRevoked) return
        val scope = api.loginScope?.takeIf(foregroundAuth::ownsLogin) ?: return
        val visit = foregroundAuth.foregroundVisit ?: return
        val localDevice = deviceId
        val id = session?.let(::sceneIdentity)?.rememberedId(localDevice) ?: return
        if (commentsLoading) {
            if (manual) {
                showCommentLoading = true
                renderComments()
            }
            return
        }
        val request = ++commentRequest
        commentsLoading = true
        showCommentLoading = manual || (recentComments == null && !commentsFailed)
        if (showCommentLoading) renderComments()
        commentJobs.execute {
            val result = runCatching {
                val data = api.call("GET", "app/sessions/$id/comments?limit=10", expectedScope = scope,
                    canSend = { foregroundAuth.foregroundVisit == visit }).data
                val items = data.optJSONArray("items") ?: throw IOException("弹幕列表响应格式有误")
                (0 until items.length()).mapNotNull(items::optJSONObject).map { item ->
                    val evidence = item.optJSONObject("evidence")?.let {
                        CommentEvidence(it.text("type"), it.text("id"), it.text("revision"),
                            it.text("product"), it.text("topic"), it.text("selector"))
                    }
                    RecentComment(item.text("id"), item.text("text"), item.text("received_at"),
                        item.text("decision"), item.text("action"), item.text("reason_code"), evidence)
                }
            }
            main.post {
                if (isDestroyed || request != commentRequest) return@post
                val previous = recentComments
                val previouslyFailed = commentsFailed
                commentsLoading = false
                val wasLoading = showCommentLoading
                showCommentLoading = false
                if (!api.isCurrent(scope) || !foregroundAuth.ownsLogin(scope) || api.installationRevoked ||
                    deviceId != localDevice || session?.let(::sceneIdentity)?.rememberedId(localDevice) != id) return@post
                if (foregroundAuth.foregroundVisit != visit) {
                    if (wasLoading) renderComments()
                    return@post
                }
                result.onSuccess { items ->
                    // Keep attached row actions current when polling returns the same snapshot.
                    if (previous != items) recentComments = items
                    commentsFailed = false
                }.onFailure { error ->
                    if (error is ApiError && error.status in listOf(401, 403, 404)) recentComments = null
                    commentsFailed = true
                }
                if (wasLoading || previouslyFailed != commentsFailed || previous != recentComments) renderComments()
            }
        }
    }

    private fun checkSceneStart(live: JSONObject, control: SceneCheckControl? = null) {
        if (control == SceneCheckControl.START && !hasCheckedLocalScene()) return
        fun targetFor(value: JSONObject) = LiveStartTarget(value.text("room_id"), value.text("mode"),
            value.text("mode") == "attended" && value.optBoolean("narration_enabled"), value.text("id"))
        val target = targetFor(live)
        val id = live.text("id")
        val phase = live.text("status")
        val generation = live.optLong("generation", -1L)
        if (id.isEmpty() || generation < 0 || !sceneStartCheckAllowed(phase, control, awaitingDeviceTransfer(live))) return
        fun latestScene() = session?.takeIf { it.text("id") == id && it.text("status") == phase &&
            it.optLong("generation", -1L) == generation && sceneUsesLocalDevice(deviceId, it.text("device_id")) }
        val confirm: (() -> Unit)? = control?.let { action ->
            { latestScene()?.let { startOrResume(it, action.action) } }
        }
        showStartReadiness(target, live.text("room_label"), { latestScene()?.let(::targetFor) }, confirm,
            confirmation = control ?: if (phase == "paused") SceneCheckControl.RESUME else SceneCheckControl.START,
            transferWaiting = { latestScene()?.let(::awaitingDeviceTransfer) == true }, readyDraft = phase == "ready")
    }

    private fun showStartReadiness(target: LiveStartTarget, roomLabel: String, currentTarget: () -> LiveStartTarget?,
                                   onConfirm: (() -> Unit)? = null, confirmation: SceneCheckControl = SceneCheckControl.START,
                                    transferWaiting: () -> Boolean = { false }, readyDraft: Boolean = false) {
        val scope = api.loginScope?.takeIf(foregroundAuth::ownsLogin) ?: return
        val visit = foregroundAuth.foregroundVisit ?: return
        if (target.roomId.isEmpty() || target.mode !in listOf("shadow", "attended") || currentTarget() != target) return
        startReadinessDialog?.dismiss()
        val localId = deviceId
        val epoch = liveViewEpoch
        val stopVersion = PlaybackStatus.stopVersion.get()
        val content = linear().apply { setPadding(dp(22), dp(6), dp(22), dp(10)) }
        content.heading(roomLabel.ifEmpty { target.roomId }, 16)
        content.description(if (target.attended) "值守播报" else "影子观察")
        val local = linear().also { content.addView(it) }
        val planInput = content.field("计划时长（分钟，选填）", "", "例如 60", InputType.TYPE_CLASS_NUMBER)
        val planButton = content.action("核对计划时长", false) { }
        val planNote = "按本次读取授权的时刻起算。开播推迟时请重新核对。"
        val planResult = content.description(planNote).apply { accessibilityLiveRegion = View.ACCESSIBILITY_LIVE_REGION_POLITE }
        var planInputVersion = 0L
        observeText(planInput) {
            planInputVersion++
            planResult.text = if (planInput.text.isBlank()) planNote else "已调整时长，请点「核对计划时长」。"
        }
        content.heading("弹幕接入", 16)
        content.description("检查期间可等待普通弹幕，也可请观众发一条。观察窗口为 $ROOM_SOURCE_CHECK_SECONDS 秒。")
        val sourceButton = content.action("检查弹幕接入", false) { }
        val sourceResult = linear().apply { accessibilityLiveRegion = View.ACCESSIBILITY_LIVE_REGION_POLITE }
        content.addView(sourceResult)
        val remote = linear().apply { accessibilityLiveRegion = View.ACCESSIBILITY_LIVE_REGION_POLITE }
        content.addView(remote)
        val feedback = content.description("").apply {
            visibility = View.GONE
            accessibilityLiveRegion = View.ACCESSIBILITY_LIVE_REGION_POLITE
            setTextColor(ERROR)
        }
        val dialog = AlertDialog.Builder(this).setTitle("开播检查")
            .setView(ScrollView(this).apply { addView(content) })
            .setNeutralButton("刷新", null).apply {
                if (onConfirm == null) setPositiveButton("关闭", null)
                else setPositiveButton(confirmation.confirmationLabel, null).setNegativeButton("取消", null)
            }.create()

        val open = AtomicBoolean(true)
        fun showingCurrentTarget() = startReadinessDialog === dialog && dialog.isShowing && !isDestroyed && loggedIn &&
            foregroundAuth.foregroundVisit == visit && foregroundAuth.ownsLogin(scope) &&
            currentPage == "直播" && epoch == liveViewEpoch && deviceId == localId && currentTarget() == target

        fun sameAccount(): Boolean = api.isCurrent(scope)

        fun isCurrent() = showingCurrentTarget() && sameAccount() &&
            (onConfirm == null || stopVersion == PlaybackStatus.stopVersion.get())

        fun sourceCheckIsCurrent() = isCurrent() && stopVersion == PlaybackStatus.stopVersion.get()

        var sourceRequest: Pair<RoomSourceCheckCancellation, Future<*>>? = null
        sourceButton.setOnClickListener {
            if (!sourceCheckIsCurrent()) {
                dialog.dismiss()
                return@setOnClickListener
            }
            if (sourceRequest != null) return@setOnClickListener
            sourceButton.isEnabled = false
            sourceResult.removeAllViews()
            sourceResult.description("正在探测直播间，连接后观察最多 $ROOM_SOURCE_CHECK_SECONDS 秒…")
            val cancellation = api.newRoomSourceCheck()
            sourceRequest = cancellation to sourceCheckJobs.submit {
                val result = runCatching { api.checkRoomSource(target.roomId, scope, cancellation).data }
                main.post {
                    if (sourceRequest?.first !== cancellation) return@post
                    val error = result.exceptionOrNull() as? ApiError
                    if (showingCurrentTarget() && stopVersion == PlaybackStatus.stopVersion.get() &&
                        (sameAccount() || api.user == null) && error != null &&
                        (error.status == 401 || error.status == 403 && !api.hasCredentials)) {
                        dialog.dismiss()
                        handleError(ApiError(error.status, sourceCheckFailureMessage(401)))
                        render()
                        return@post
                    }
                    if (!sourceCheckIsCurrent()) {
                        if (dialog.isShowing) dialog.dismiss()
                        return@post
                    }
                    sourceRequest = null
                    sourceButton.isEnabled = true
                    sourceResult.removeAllViews()
                    val lines = result.getOrNull()?.let(::roomSourceCheckSnapshot)
                        ?.let { sourceCheckLines(target.roomId, it, ::diagnosticTime) }
                    if (lines == null) sourceResult.description(sourceCheckFailureMessage(error?.status)).setTextColor(ERROR)
                    else lines.forEach { sourceResult.description(it) }
                }
            }
        }

        fun paintLocal() {
            local.removeAllViews()
            local.heading("本机检查", 16)
            if (api.installationRevoked) local.description(INSTALLATION_REVOKED_MESSAGE).setTextColor(ERROR)
            if (transferWaiting()) local.description(TRANSFER_WAIT_MESSAGE).setTextColor(ERROR)
            if (target.attended) {
                local.description(if (verifiedUsb()) "USB 回送 · 已通过" else "USB 回送 · 请在设备页完成麦克风回送测试。")
                local.description(if (PlaybackStatus.connected) "设备通道 · 已连接" else "设备通道 · 请在设备页连接。")
                local.bindPlaybackNotificationAccess(::isCurrent).invoke()
            } else local.description("影子观察无需 USB 回送或设备通道。")
        }

        dialog.setOnDismissListener {
            open.set(false)
            sourceRequest?.let { (cancellation, job) ->
                cancellation.cancel()
                job.cancel(false)
            }
            sourceRequest = null
            if (startReadinessDialog === dialog) startReadinessDialog = null
        }
        dialog.setOnShowListener {
            dialog.window?.setSoftInputMode(WindowManager.LayoutParams.SOFT_INPUT_STATE_ALWAYS_HIDDEN)
            val refresh = dialog.getButton(AlertDialog.BUTTON_NEUTRAL)
            val start = dialog.getButton(AlertDialog.BUTTON_POSITIVE)
            val resuming = confirmation == SceneCheckControl.RESUME
            var lastAcceptedTime: Instant? = null
            var roomAuthorizationProblem: String? = null
            var occupancyProblem: String? = null
            fun load(plannedMinutes: Int? = null) {
                if (!isCurrent()) {
                    dialog.dismiss()
                    return
                }
                if (!refresh.isEnabled) return
                val checkedInput = planInputVersion
                refresh.isEnabled = false
                planButton.isEnabled = false
                paintLocal()
                if (plannedMinutes == null) {
                    if (onConfirm != null) start.isEnabled = false
                    roomAuthorizationProblem = null
                    feedback.visibility = View.GONE
                    remote.removeAllViews()
                    remote.description("正在读取服务端检查…")
                    if (planInput.text.isNotBlank()) planResult.text = "请重新核对计划时长。"
                } else {
                    planResult.text = "正在核对 $plannedMinutes 分钟的授权覆盖…"
                }
                val path = target.path(localId, plannedMinutes)
                commentJobs.execute {
                    val result = runCatching {
                        api.call("GET", path, expectedScope = scope,
                            canSend = { open.get() && foregroundAuth.foregroundVisit == visit }).data
                    }
                    main.post {
                        val error = result.exceptionOrNull()
                        if (showingCurrentTarget() && (sameAccount() || api.user == null) && error is ApiError &&
                            (error.status == 401 || error.status == 403 && !api.hasCredentials)) {
                            dialog.dismiss()
                            handleError(error)
                            render()
                            return@post
                        }
                        if (!isCurrent()) {
                            if (dialog.isShowing) dialog.dismiss()
                            return@post
                        }
                        refresh.isEnabled = true
                        planButton.isEnabled = true
                        if (onConfirm != null) start.isEnabled = true
                        if (plannedMinutes != null && checkedInput != planInputVersion) return@post
                        val snapshot = result.getOrNull()
                        val asOf = snapshot?.let {
                            currentStartReadinessTime(target, it.text("room_id"), it.text("mode"), it.text("as_of"), lastAcceptedTime)
                        }
                        if (plannedMinutes != null) {
                            val plan = snapshot?.optJSONObject("plan")
                            val coverage = if (asOf == null || plan == null) null else
                                startReadinessPlanText(asOf, plannedMinutes, plan.opt("minutes"), plan::text)
                            planResult.text = coverage
                                ?: "暂无法核对计划时长。旧版服务可能不提供此结果。"
                        }
                        val checks = snapshot?.takeIf { asOf != null }?.optJSONObject("checks")
                        val authorization = checks?.text("room_authorization")
                        val authorizationProblem = liveStartAuthorizationProblem(authorization, target.attended, readyDraft, resuming)
                        val lines = checks?.let { liveStartReadinessLines(it::text, authorizationProblem.takeIf { onConfirm == null }) }
                        val occupancy = checks?.text("occupancy")
                        val currentOccupancyProblem = liveStartOccupancyProblem(occupancy)
                        if (plannedMinutes != null && lines == null && authorizationProblem == null && currentOccupancyProblem == null) return@post
                        roomAuthorizationProblem = authorizationProblem
                        occupancyProblem = liveStartOccupancyProblem(occupancy, occupancyProblem)
                        paintLocal()
                        feedback.visibility = View.GONE
                        remote.removeAllViews()
                        remote.heading("服务端检查", 16)
                        if (asOf != null) lastAcceptedTime = asOf
                        val time = asOf?.toString()?.let(::diagnosticTime)
                        if (time != null && lines != null) {
                            lines.forEach { remote.description(it) }
                            remote.description("读取时间  $time")
                        } else {
                            remote.description(roomAuthorizationProblem
                                ?: "暂时无法读取开播检查。旧版服务可能不提供该接口，可刷新后重试。")
                                .setTextColor(ERROR)
                        }
                        occupancyProblem?.takeIf { lines == null || currentOccupancyProblem == null }?.let { problem ->
                            val label = if (currentOccupancyProblem == null) "上次检查的场次占用" else "场次占用"
                            remote.description("$label · $problem").setTextColor(ERROR)
                        }
                        if (asOf != null && authorization == "valid") {
                            snapshot?.optJSONObject("authorization_window")?.let { window ->
                                startAuthorizationWindowText(asOf, window::text)?.let { remote.description(it) }
                            }
                        }
                        if (onConfirm != null) {
                            val knownFixture = time != null && lines != null && checks?.text("source") == "fixture"
                            remote.description(when {
                                knownFixture && resuming -> "确认后恢复本地联调。"
                                knownFixture -> "确认后进入本地联调。"
                                resuming -> "请先在抖音确认所选房间仍在直播。"
                                else -> "请先在抖音确认所选房间已开播。"
                            })
                            remote.description("以上是预检快照，确认后服务端会重新核对场次条件。")
                        }
                    }
                }
            }
            if (onConfirm != null) start.setOnClickListener {
                if (!isCurrent()) {
                    dialog.dismiss()
                    return@setOnClickListener
                }
                val problem = when {
                    busy -> "请等待当前操作完成后重试。"
                    pendingTransfer != null -> "请先核对上次换机结果。"
                    api.installationRevoked -> INSTALLATION_REVOKED_MESSAGE
                    resuming && transferWaiting() -> TRANSFER_WAIT_MESSAGE
                    else -> roomAuthorizationProblem ?: occupancyProblem ?: startDeviceProblem(target.attended)
                }
                if (problem != null) {
                    paintLocal()
                    feedback.text = problem
                    feedback.visibility = View.VISIBLE
                    return@setOnClickListener
                }
                dialog.dismiss()
                onConfirm()
            }
            refresh.setOnClickListener { load() }
            planButton.setOnClickListener {
                val minutes = liveStartPlannedMinutes(planInput.text.toString())
                if (minutes == null) planResult.text = "请输入大于 0 的整数分钟（最多 2147483647）。"
                else {
                    getSystemService(InputMethodManager::class.java).hideSoftInputFromWindow(planInput.windowToken, 0)
                    load(minutes)
                }
            }
            load()
        }
        startReadinessDialog = dialog
        dialog.show()
    }

    private fun roomSourceCheckSnapshot(data: JSONObject): RoomSourceCheckSnapshot? {
        val observation = when (val item = data.opt("observation")) {
            null, JSONObject.NULL -> null
            is JSONObject -> SourceCheckObservation(item.text("received_at"), item.text("source_at").ifEmpty { null },
                item.opt("fresh_comment") as? Boolean ?: return null)
            else -> return null
        }
        return RoomSourceCheckSnapshot(data.text("room_id"), data.text("as_of"), data.optInt("observation_seconds", -1),
            data.text("source_probe"), data.text("source_observation"), observation)
    }

    private fun showAudioReadiness(roomId: String, roomLabel: String, roomIsCurrent: () -> Boolean) {
        if (roomId.isEmpty() || !roomIsCurrent()) return
        val scope = api.loginScope?.takeIf(foregroundAuth::ownsLogin) ?: return
        val visit = foregroundAuth.foregroundVisit ?: return
        audioReadinessDialog?.dismiss()
        val epoch = liveViewEpoch
        val path = "rooms/${URLEncoder.encode(roomId, "UTF-8")}/audio-readiness"
        val panel = linear().apply { setPadding(dp(22), dp(6), dp(22), dp(10)) }
        val content = linear().also(panel::addView)
        val webPreparation = panel.action("在网页准备此房间", false) { }.apply { isEnabled = false }
        val dialog = AlertDialog.Builder(this).setTitle("语音准备状态")
            .setView(ScrollView(this).apply { addView(panel) })
            .setPositiveButton("关闭", null).setNeutralButton("刷新", null).create()
        val open = AtomicBoolean(true)
        var handoffRoomId: String? = null
        fun showingTarget() = audioReadinessDialog === dialog && dialog.isShowing && !isDestroyed && loggedIn &&
            currentPage == "直播" && epoch == liveViewEpoch && foregroundAuth.foregroundVisit == visit &&
            foregroundAuth.ownsLogin(scope) && roomIsCurrent()
        fun isCurrent() = showingTarget() && api.isCurrent(scope)

        webPreparation.setOnClickListener {
            if (!isCurrent()) {
                dialog.dismiss()
                return@setOnClickListener
            }
            val target = handoffRoomId ?: return@setOnClickListener
            val url = api.merchantAudioReadinessUrl(scope, target) ?: return@setOnClickListener
            openMerchantWebPage(url)
        }
        dialog.setOnDismissListener {
            open.set(false)
            if (audioReadinessDialog === dialog) audioReadinessDialog = null
        }
        dialog.setOnShowListener {
            val refresh = dialog.getButton(AlertDialog.BUTTON_NEUTRAL)
            fun load() {
                if (!isCurrent()) {
                    dialog.dismiss()
                    return
                }
                refresh.isEnabled = false
                handoffRoomId = null
                webPreparation.isEnabled = false
                content.removeAllViews()
                content.heading(roomLabel, 16)
                content.description("正在读取语音准备状态…")
                commentJobs.execute {
                    val result = runCatching {
                        val data = api.call("GET", path, expectedScope = scope,
                            canSend = { open.get() && foregroundAuth.foregroundVisit == visit }).data
                        audioReadinessLines(roomId, data) to audioReadinessHandoffRoomId(roomId,
                            data.text("room_id"), data.text("status"))
                    }
                    main.post {
                        val error = result.exceptionOrNull() as? ApiError
                        if (showingTarget() && foregroundAuth.confirmRevocation(scope, error?.status, api.loginScope) &&
                            applyForegroundRevocation()) return@post
                        if (!isCurrent()) {
                            if (dialog.isShowing) dialog.dismiss()
                            return@post
                        }
                        refresh.isEnabled = true
                        content.removeAllViews()
                        content.heading(roomLabel, 16)
                        result.onSuccess { (lines, target) ->
                            lines.forEach { content.description(it) }
                            handoffRoomId = target
                            webPreparation.isEnabled = target != null
                        }.onFailure {
                            content.description("暂时无法读取语音准备状态，请重试。").setTextColor(ERROR)
                        }
                    }
                }
            }
            refresh.setOnClickListener { load() }
            load()
        }
        audioReadinessDialog = dialog
        dialog.show()
    }

    private fun audioReadinessLines(roomId: String, snapshot: JSONObject): List<String> {
        if (snapshot.text("room_id") != roomId) throw IOException("语音准备状态的房间不一致")
        val time = diagnosticTime(snapshot.text("as_of")) ?: throw IOException("语音准备状态缺少读取时间")
        fun counts(key: String, label: String, unit: String): String {
            val data = snapshot.optJSONObject(key) ?: throw IOException("语音准备数量不可用")
            val published = data.optInt("published", -1)
            val prepared = data.optInt("prepared", -1)
            if (prepared !in 0..published) throw IOException("语音准备数量无效")
            return if (published == 0) "$label  暂无已发布内容" else "$label  已准备 $prepared / 已发布 $published $unit"
        }
        val lines = when (snapshot.text("status")) {
            "available" -> listOfNotNull(snapshot.text("voice_label").takeIf(String::isNotEmpty)?.let { "默认音色  $it" },
                counts("faq", "常用回复", "条"), counts("narration", "空闲讲解", "句"))
            "playback_not_authorized" -> listOf("此房间尚未获准播报。")
            "voice_unavailable" -> listOf("当前默认音色不可用。")
            else -> throw IOException("无法识别语音准备状态")
        }
        return lines + "读取时间  $time"
    }

    private fun showDiagnostics(sessionId: String) {
        val scope = api.loginScope ?: return
        val identity = session?.let(::sceneIdentity) ?: return
        val displayedId = diagnosticId(sessionId) ?: return
        if (api.installationRevoked || identity.rememberedId(deviceId) != sessionId) return
        diagnosticDialog?.dismiss()
        val epoch = liveViewEpoch
        val localDeviceId = deviceId
        val panel = linear().apply { setPadding(dp(22), dp(6), dp(22), dp(10)) }
        panel.description("业务场次编号  $displayedId").setTextIsSelectable(true)
        val stopResult = panel.description("").apply { accessibilityLiveRegion = View.ACCESSIBILITY_LIVE_REGION_POLITE }
        val copy = panel.action("复制本次诊断摘要", false) { }.apply { isEnabled = false }
        val copyHint = panel.description("场次状态已变化，请刷新后复制。").apply { visibility = View.GONE }
        val webReport = panel.action("在网页查看此场次", false) { }.apply { isEnabled = false }
        val listenerChecks = panel.action("观众端听音记录", false) { }
        val content = linear().also { panel.addView(it) }
        val dialog = AlertDialog.Builder(this)
            .setTitle(if (identity.status in terminalStates) "最近场次诊断" else "场次诊断")
            .setView(ScrollView(this).apply { addView(panel) })
            .setPositiveButton("关闭", null)
            .setNeutralButton("刷新", null)
            .create()
        var snapshot: JSONObject? = null
        var snapshotScene: DiagnosticSummaryScene? = null
        var selectedEventId = ""
        var selectedTrace: JSONObject? = null
        var listenerDialog: ListenerCheckDialog? = null
        var listenerScene: DiagnosticSummaryScene? = null
        fun scopedScene(): JSONObject? = session?.takeIf {
            diagnosticDialog === dialog && dialog.isShowing && !isDestroyed && loggedIn && currentPage == "直播" &&
                liveViewEpoch == epoch && deviceId == localDeviceId && sceneIdentity(it).rememberedId(localDeviceId) == sessionId
        }
        fun localDiagnosticScene(): DiagnosticSummaryScene? = scopedScene()?.let {
            DiagnosticSummaryScene(sessionId, it.text("source"), it.text("mode"), it.text("status"), it.optLong("generation"),
                stopEvidence(it))
        }
        fun currentSummaryScene(): DiagnosticSummaryScene? = localDiagnosticScene()?.takeIf {
            api.isCurrent(scope) && !api.installationRevoked
        }
        fun reportTaskId(scene: DiagnosticSummaryScene?): String? =
            diagnosticReportTaskId(snapshotScene, scene, selectedTrace?.let { it::text })

        fun updateControls() {
            val current = currentSummaryScene()
            val evidence = current?.stopEvidence
            stopResult.visibility = if (evidence == null) View.GONE else View.VISIBLE
            val stopText = evidence?.let {
                val label = if (it == SceneStopEvidence.WAITING && !currentSceneStatus.isRecent(SystemClock.elapsedRealtime())) {
                    "上次确认的停声状态"
                } else "停声确认"
                "$label  ${it.label}"
            }.orEmpty()
            if (stopResult.text.toString() != stopText) stopResult.text = stopText
            val enabled = diagnosticSummaryCurrent(snapshotScene, current)
            copy.isEnabled = enabled
            copyHint.visibility = if (snapshotScene != null && !enabled) View.VISIBLE else View.GONE
            webReport.isEnabled = current != null && foregroundAuth.ownsLogin(scope)
            webReport.text = if (reportTaskId(current) != null) "在网页查看所选任务" else "在网页查看此场次"
            if (listenerDialog?.dialog?.isShowing == true && listenerScene != current) listenerDialog?.close?.invoke()
        }
        copy.setOnClickListener {
            val accepted = snapshotScene ?: return@setOnClickListener
            val displayed = snapshot ?: return@setOnClickListener
            if (!diagnosticSummaryCurrent(accepted, currentSummaryScene())) {
                updateControls()
                return@setOnClickListener
            }
            val summary = diagnosticSummaryText(accepted, displayed::text, selectedTrace?.let { trace -> trace::text })
                ?: return@setOnClickListener
            val clipboard = getSystemService(ClipboardManager::class.java) ?: return@setOnClickListener
            clipboard.setPrimaryClip(ClipData.newPlainText("场次诊断摘要", summary))
            Toast.makeText(this, "已复制诊断摘要", Toast.LENGTH_SHORT).show()
        }
        webReport.setOnClickListener {
            val scene = currentSummaryScene() ?: return@setOnClickListener
            openMerchantReports(scope, scene.id, reportTaskId(scene))
        }
        listenerChecks.setOnClickListener {
            val scene = currentSummaryScene() ?: return@setOnClickListener
            val taskId = reportTaskId(scene)
            listenerDialog?.close?.invoke()
            listenerScene = scene
            listenerDialog = showListenerChecks(scene, scope, taskId, ::localDiagnosticScene)
        }
        dialog.setOnDismissListener {
            listenerDialog?.close?.invoke()
            if (diagnosticDialog === dialog) {
                diagnosticDialog = null
                refreshDiagnosticControls = null
            }
        }
        dialog.setOnShowListener {
            val refresh = dialog.getButton(AlertDialog.BUTTON_NEUTRAL)
            fun load() {
                val requestScene = currentSummaryScene() ?: run {
                    dialog.dismiss()
                    return
                }
                refresh.isEnabled = false
                snapshotScene = null
                updateControls()
                if (snapshot == null) {
                    content.removeAllViews()
                    content.description("正在读取场次诊断…")
                }
                commentJobs.execute {
                    val result = runCatching { api.call("GET", "app/sessions/$sessionId/diagnostics", expectedScope = scope).data }
                    main.post {
                        if (isDestroyed || !dialog.isShowing) return@post
                        val error = result.exceptionOrNull()
                        val hasScopedScene = scopedScene() != null
                        val scopedLogin = api.isCurrent(scope)
                        if (hasScopedScene && (scopedLogin || api.user == null) && error is ApiError &&
                            (error.status == 401 || error.status == 403 && !api.hasCredentials)) {
                            handleError(error)
                            render()
                            return@post
                        }
                        if (!hasScopedScene || !scopedLogin || api.installationRevoked) {
                            dialog.dismiss()
                            return@post
                        }
                        if (error is ApiError && error.status == 404 && error.code == "session_not_found") {
                            releaseLocalScene("此场次已不可用，已清除本机记录。")
                            render()
                            return@post
                        }
                        refresh.isEnabled = true
                        content.removeAllViews()
                        result.onSuccess {
                            snapshot = it
                            snapshotScene = requestScene.takeIf { _ -> diagnosticTime(it.text("as_of")) != null }
                        }.onFailure { error ->
                            if (error is ApiError && error.status in listOf(401, 403, 404)) snapshot = null
                            content.description(if (snapshot == null) "场次诊断暂不可用，请重试"
                            else "刷新失败，显示上次读取的快照").setTextColor(ERROR)
                        }
                        selectedTrace = null
                        snapshot?.let { displayed ->
                            showDiagnosticSnapshot(content, displayed, identity.source, selectedEventId) { id, trace ->
                                if (snapshot === displayed && diagnosticDialog === dialog) {
                                    selectedEventId = id
                                    selectedTrace = trace
                                    updateControls()
                                }
                            }
                        }
                        updateControls()
                    }
                }
            }
            refresh.setOnClickListener { load() }
            refreshDiagnosticControls = ::updateControls
            load()
        }
        diagnosticDialog = dialog
        dialog.show()
    }

    private fun showListenerChecks(scene: DiagnosticSummaryScene, scope: LoginScope, selectedTaskId: String?,
                                   currentScene: () -> DiagnosticSummaryScene?): ListenerCheckDialog? {
        val visit = foregroundAuth.foregroundVisit ?: return null
        val open = AtomicBoolean(true)
        val path = "reports/sessions/${URLEncoder.encode(scene.id, "UTF-8")}/listener-checks"
        var registration: AlertDialog? = null
        var displayedTasks: List<ListenerTaskText>? = null
        val panel = linear().apply { setPadding(dp(22), dp(6), dp(22), dp(10)) }
        panel.description("设备回执记录终端送音状态。独立观众听音由现场人员核对后登记。")
        val number = panel.field("任务编号", selectedTaskId.orEmpty(), "输入本场的任务编号",
            InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_FLAG_NO_SUGGESTIONS)
        val specific = panel.action("按编号查询", false) { }
        val recent = panel.action("查看最近任务", false) { }
        val body = linear().apply { accessibilityLiveRegion = View.ACCESSIBILITY_LIVE_REGION_POLITE }
        panel.addView(body)
        val dialog = AlertDialog.Builder(this).setTitle("观众端听音记录")
            .setView(ScrollView(this).apply { addView(panel) })
            .setPositiveButton("关闭", null).create()

        fun deactivate() {
            open.set(false)
            registration?.dismiss()
        }
        fun close() {
            deactivate()
            dialog.dismiss()
        }
        fun canSend() = open.get() && foregroundAuth.foregroundVisit == visit
        fun sameScene() = canSend() && dialog.isShowing && !isDestroyed && currentScene() == scene
        fun isCurrent() = sameScene() && foregroundAuth.ownsLogin(scope) && api.isCurrent(scope) && !api.installationRevoked
        fun load(taskId: String?, afterSave: Boolean = false) {
            if (!isCurrent()) {
                close()
                return
            }
            displayedTasks = null
            specific.isEnabled = false
            recent.isEnabled = false
            number.isEnabled = false
            body.removeAllViews()
            body.description(if (afterSave) "听音已登记，正在刷新此任务…" else "正在读取听音记录…")
            val filter = taskId?.let { "?task_id=${URLEncoder.encode(it, "UTF-8")}" }.orEmpty()
            commentJobs.execute {
                val result = runCatching {
                    api.call("GET", path + filter, expectedScope = scope, canSend = ::canSend).data
                }
                main.post {
                    val error = result.exceptionOrNull() as? ApiError
                    if (sameScene() && (api.isCurrent(scope) || api.user == null) && error != null &&
                        (error.status == 401 || error.status == 403 && !api.hasCredentials)) {
                        close()
                        handleError(ApiError(error.status, listenerCheckReadError(401, "")))
                        render()
                        return@post
                    }
                    if (!isCurrent()) {
                        if (dialog.isShowing) close()
                        return@post
                    }
                    specific.isEnabled = true
                    recent.isEnabled = true
                    number.isEnabled = true
                    body.removeAllViews()
                    val snapshot = result.getOrNull()?.takeIf { it.text("session_id") == scene.id && it.text("source") == scene.source }
                    val asOf = snapshot?.text("as_of")?.let(::diagnosticTime)
                    val tasks = snapshot?.optJSONArray("items")?.let(::listenerTasks)
                        ?.takeIf { taskId == null || it.singleOrNull()?.taskId == taskId }
                    if (asOf == null || tasks == null) {
                        if (afterSave) body.description("听音已登记。此任务暂未刷新，请按编号重新查询。")
                        body.description(listenerCheckReadError(error?.status, error?.code.orEmpty())).setTextColor(ERROR)
                        return@post
                    }
                    displayedTasks = tasks
                    if (afterSave) body.description("听音已登记。")
                    val source = if (scene.source == "fixture") "本地联调" else "抖音评论源"
                    body.description("$source · 快照时间 $asOf")
                    if (tasks.isEmpty()) body.description("本场暂无可查询的已派发任务。")
                    else tasks.forEach { task ->
                        body.heading(task.heading, 16)
                        body.description("任务编号  ${task.taskId}").setTextIsSelectable(true)
                        task.lines.forEach { body.description(it) }
                        body.action("登记听音", false) {
                            if (!isCurrent() || displayedTasks !== tasks || registration?.isShowing == true) return@action
                            registration = showListenerRegistration(scene.id, task.taskId, scope, path, ::canSend,
                                { sameScene() && displayedTasks === tasks }) {
                                if (!isCurrent()) return@showListenerRegistration
                                number.setText(task.taskId)
                                load(task.taskId, afterSave = true)
                            }
                        }
                    }
                }
            }
        }

        specific.setOnClickListener {
            val id = diagnosticId(number.text.toString().trim())
            if (id == null) {
                body.removeAllViews()
                body.description("请输入有效的任务编号。").setTextColor(ERROR)
            } else load(id)
        }
        recent.setOnClickListener { load(null) }
        dialog.setOnDismissListener { deactivate() }
        dialog.setOnShowListener {
            dialog.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener { close() }
            load(selectedTaskId)
        }
        dialog.window?.setSoftInputMode(WindowManager.LayoutParams.SOFT_INPUT_STATE_ALWAYS_HIDDEN)
        dialog.show()
        return ListenerCheckDialog(dialog, ::close)
    }

    private fun showListenerRegistration(
        sceneId: String, taskId: String, scope: LoginScope, path: String, parentOpen: () -> Boolean,
        parentShowing: () -> Boolean, onSaved: () -> Unit,
    ): AlertDialog {
        val open = AtomicBoolean(true)
        val zone = ZoneId.systemDefault()
        val panel = linear().apply { setPadding(dp(22), dp(6), dp(22), dp(10)) }
        panel.description("任务编号  $taskId").setTextIsSelectable(true)
        val status = panel.description("").apply { accessibilityLiveRegion = View.ACCESSIBILITY_LIVE_REGION_POLITE }
        val resultCodes = listOf("") + listenerResults.keys
        val result = panel.selector(listOf("请选择听音结果") + listenerResults.values, 0)
        val time = panel.field("观察时间（选填 · 手机时区 ${zone.id}）", "", "YYYY-MM-DD HH:mm · 留空用服务端时间")
        val delay = panel.field("实测延迟（选填 · 毫秒）", "", "仅在听到时填写", InputType.TYPE_CLASS_NUMBER)
        val label = panel.field("收听设备说明（选填）", "", "最多 64 字")
        val note = panel.field("备注（选填）", "", "最多 240 字", lines = 2)
        val fields = listOf(time, delay, label, note)
        fields.forEach {
            it.importantForAutofill = View.IMPORTANT_FOR_AUTOFILL_NO
            it.isSaveEnabled = false
        }
        val dialog = AlertDialog.Builder(this).setTitle("登记独立观众听音")
            .setView(ScrollView(this).apply { addView(panel) })
            .setNegativeButton("取消", null).setPositiveButton("保存登记", null).create()
        fun canSend() = open.get() && parentOpen()
        fun showing() = canSend() && dialog.isShowing && parentShowing()
        fun current() = showing() && api.isCurrent(scope) && foregroundAuth.ownsLogin(scope) && !api.installationRevoked
        fun feedback(message: String, error: Boolean = true) {
            status.text = message
            status.setTextColor(if (error) ERROR else MUTED)
        }
        var sending = false
        fun selectedResult() = resultCodes.getOrNull(result.selectedItemPosition).orEmpty()
        fun updateDelay() {
            delay.isEnabled = !sending && selectedResult() in listOf("audible", "partial")
        }
        result.onItemSelectedListener = object : AdapterView.OnItemSelectedListener {
            override fun onItemSelected(parent: AdapterView<*>?, view: View?, position: Int, id: Long) = updateDelay()
            override fun onNothingSelected(parent: AdapterView<*>?) = updateDelay()
        }
        dialog.setOnDismissListener { open.set(false) }
        dialog.setOnShowListener {
            val save = dialog.getButton(AlertDialog.BUTTON_POSITIVE)
            dialog.getButton(AlertDialog.BUTTON_NEGATIVE).setOnClickListener {
                open.set(false)
                dialog.dismiss()
            }
            updateDelay()
            fun setSending(value: Boolean) {
                sending = value
                save.isEnabled = !value
                result.isEnabled = !value
                fields.forEach { it.isEnabled = !value }
                updateDelay()
            }
            save.setOnClickListener {
                if (sending || !current()) return@setOnClickListener
                val payload = try {
                    normalizeListenerRegistration(taskId, selectedResult(), time.text.toString(), delay.text.toString(),
                        label.text.toString(), note.text.toString(), zone)
                } catch (error: IllegalArgumentException) {
                    feedback(error.message ?: "请核对听音登记内容。")
                    return@setOnClickListener
                }
                val attempt = listenerWrites.begin(scope, sceneId, payload) ?: run {
                    feedback("上一笔听音登记正在提交，请稍后保存。")
                    return@setOnClickListener
                }
                setSending(true)
                feedback("正在保存听音登记…", error = false)
                commentJobs.execute {
                    val response = runCatching {
                        api.call("POST", path, json("task_id" to payload.taskId, "result" to payload.result,
                            "observed_at" to payload.observedAt, "delay_ms" to payload.delayMs,
                            "device_label" to payload.deviceLabel, "note" to payload.note),
                            idempotencyKey = attempt.key, expectedScope = scope, canSend = ::canSend).data
                    }
                    main.post {
                        val error = response.exceptionOrNull() as? ApiError
                        val visible = current()
                        val confirmed = visible && response.getOrNull()?.let {
                            it.has("delay_ms") && listenerRegistrationConfirmed(payload,
                                it.opt("delay_ms").takeUnless { value -> value === JSONObject.NULL }, it::text)
                        } == true
                        listenerWrites.finish(attempt, confirmed, error?.status == 409 && error.code == "idempotency_conflict")
                        if (showing() && foregroundAuth.confirmRevocation(scope, error?.status, api.loginScope)) {
                            applyForegroundRevocation()
                            return@post
                        }
                        if (!visible) return@post
                        if (confirmed) {
                            open.set(false)
                            dialog.dismiss()
                            onSaved()
                        } else {
                            setSending(false)
                            feedback(listenerCheckWriteError(error?.status, error?.code.orEmpty()))
                        }
                    }
                }
            }
        }
        dialog.window?.setSoftInputMode(WindowManager.LayoutParams.SOFT_INPUT_STATE_ALWAYS_HIDDEN)
        dialog.show()
        return dialog
    }

    private fun listenerTasks(items: JSONArray): List<ListenerTaskText>? = (0 until items.length()).map { index ->
        val item = items.optJSONObject(index) ?: return null
        val observed = when (val unloaded = item.opt("latest_check")) {
            null, JSONObject.NULL -> null
            is JSONObject -> ListenerObservation(unloaded.text("result"), unloaded.text("observed_at"),
                unloaded.optInt("delay_ms", -1).takeIf { it >= 0 }, unloaded.text("device_label"), unloaded.text("note"))
            else -> return null
        }
        val terminal = item.optJSONObject("device_terminal_receipt")?.let {
            ListenerTerminalReceipt(it.text("status"), it.text("received_at"), it.text("error_code"))
        }
        val task = ListenerTaskSnapshot(item.text("task_id"), item.text("kind"), item.text("status"),
            item.text("dispatched_at"), item.text("device_completed_at"), observed, item.optInt("check_count"), terminal)
        listenerTaskText(task, ::diagnosticTime) ?: return null
    }

    private fun showDiagnosticSnapshot(content: LinearLayout, snapshot: JSONObject, sceneSource: String, selectedEventId: String,
                                       selectEvent: (String, JSONObject) -> Unit) {
        val source = diagnosticSourceStateLabel(snapshot.text("source_state"))
        val device = diagnosticDeviceStateLabel(snapshot.text("device_state"))
        val usbStatus = if (snapshot.optBoolean("usb_ready")) "USB 已报告就绪" else "USB 未就绪"
        content.description("$source · $device · $usbStatus")
        content.diagnosticTimes(snapshot, diagnosticSnapshotTimes)

        renderCommentOutcomes(content, sceneSource, snapshot.optJSONObject("comment_outcomes"))
        renderReplyLatency(content, snapshot.optJSONObject("reply_latency"))
        content.heading("最近送音链路", 17)
        val rows = snapshot.optJSONArray("traces")
        val traces = if (rows == null) emptyList() else (0 until rows.length()).mapNotNull(rows::optJSONObject)
        if (traces.isEmpty()) {
            content.description("本场暂无可追踪的评论")
            return
        }
        val selected = traces.indexOfFirst { it.text("event_id") == selectedEventId }.coerceAtLeast(0)
        val details = linear()
        fun showTrace(index: Int) {
            val trace = traces.getOrNull(index) ?: return
            selectEvent(if (index == 0) "" else trace.text("event_id"), trace)
            details.removeAllViews()
            renderDiagnosticTrace(details, trace)
        }
        if (traces.size > 1) {
            content.selector(traces.mapIndexed { index, trace ->
                val label = if (index == 0) "最新" else "第 ${index + 1} 条"
                val received = diagnosticTime(trace.text("received_at"))
                if (received == null) label else "$label · $received"
            }, selected).onItemSelectedListener = object : AdapterView.OnItemSelectedListener {
                override fun onItemSelected(parent: AdapterView<*>?, view: View?, position: Int, id: Long) {
                    if (parent?.isAttachedToWindow == true) showTrace(position)
                }

                override fun onNothingSelected(parent: AdapterView<*>?) = Unit
            }
        }
        content.addView(details)
        showTrace(selected)
    }

    private fun renderCommentOutcomes(content: LinearLayout, sceneSource: String, outcomes: JSONObject?) {
        content.heading("本场弹幕结果", 17)
        val row = outcomes?.optJSONArray("items")?.takeIf { it.length() == 1 }?.optJSONObject(0)
        val lines = row?.let {
            diagnosticCommentOutcomeLines(sceneSource, it.text("source")) { field ->
                when (val value = it.opt(field)) {
                    is Int -> value.toLong()
                    is Long -> value
                    else -> null
                }
            }
        }
        (lines ?: listOf("本场弹幕结果统计暂不可用。")).forEach { content.description(it) }
    }

    private fun renderReplyLatency(content: LinearLayout, latency: JSONObject?) {
        content.heading("本场回复时延", 17)
        content.description("统计后端收到评论到收到设备起播回执的时间。观众端收听需单独验证。")
        val tasks = latency?.optInt("reply_tasks", -1) ?: -1
        val samples = latency?.optInt("sample_count", -1) ?: -1
        val expired = latency?.optInt("expired_without_play_count", -1) ?: -1
        if (latency == null || samples !in 0..tasks || expired !in 0..(tasks - samples)) {
            content.description("暂无本场回复时延统计。")
            return
        }
        val source = when (latency.text("source")) {
            "douyinlive" -> "抖音评论源"
            "fixture" -> "本地联调数据"
            else -> "统计来源未知"
        }
        content.description("$source · 回复任务 $tasks 条 · 有效样本 $samples 条")
        content.description("无有效起播样本 ${tasks - samples} 条 · 过期且无起播回执 $expired 条")
        if (samples == 0) {
            content.description("暂无有效起播样本，P50 和 P95 暂无数据。")
        } else {
            fun milliseconds(key: String): String = latency.optLong(key, -1L)
                .takeIf { it >= 0 }?.let { "$it ms" } ?: "暂无数据"
            content.description("P50  ${milliseconds("p50_ms")} · P95  ${milliseconds("p95_ms")}")
        }
    }

    private fun renderDiagnosticTrace(details: LinearLayout, trace: JSONObject) {
        val decision = trace.text("decision")
        val labels = listOf(commentDecisionLabel(decision).ifEmpty { decision },
            commentReasonLabel(trace.text("reason_code"))).filter(String::isNotEmpty).distinct()
        if (labels.isNotEmpty()) details.description(labels.joinToString(" · "))
        diagnosticTaskStateLabel(trace.text("task_status"), trace.text("completed_at"))?.let {
            details.description("任务状态  $it")
        }
        details.diagnosticTimes(trace, diagnosticTraceTimes)
        val elapsed = trace.optLong("receive_to_play_ms", -1L)
        if (elapsed >= 0) details.description("评论接收至设备起播回执  $elapsed ms")
        listOf("event_id" to "事件", "task_id" to "任务").forEach { (key, label) ->
            val value = trace.text(key)
            if (value.isNotEmpty()) details.description("$label  $value").apply {
                textSize = 12f
                setTextIsSelectable(true)
            }
        }
    }

    private fun LinearLayout.diagnosticTimes(data: JSONObject, fields: List<Pair<String, String>>) {
        fields.forEach { (key, label) ->
            diagnosticTime(data.text(key))?.let { description("$label  $it") }
        }
    }

    private fun diagnosticTime(value: String): String? = runCatching {
        DIAGNOSTIC_TIME.format(OffsetDateTime.parse(value).atZoneSameInstant(ZoneId.systemDefault()))
    }.getOrNull()

    private fun renderComments() {
        val panel = commentPanel ?: return
        panel.removeAllViews()
        val comments = recentComments.orEmpty()
        val scope = api.loginScope?.takeIf(foregroundAuth::ownsLogin)
        val localDevice = deviceId
        val sceneId = session?.let(::sceneIdentity)?.rememberedId(localDevice)
        when {
            session == null -> panel.description(if (needsLocalSceneRestore()) "核对本机场次后可查看弹幕" else "场次创建后显示弹幕")
            showCommentLoading -> panel.description("正在读取弹幕…")
            commentsFailed -> panel.description(if (comments.isEmpty()) "暂时无法读取弹幕，请重试"
                else "刷新失败，显示上次读取的弹幕").setTextColor(ERROR)
            comments.isEmpty() -> panel.description("本场暂无弹幕")
        }
        comments.forEach { comment ->
            val time = runCatching {
                "接收 " + COMMENT_TIME.format(Instant.parse(comment.receivedAt).atZone(ZoneId.systemDefault()))
            }.getOrNull()
            val decision = commentDecisionLabel(comment.decision)
            val details = listOfNotNull(time, decision.ifEmpty { null }).joinToString(" · ")
            if (scope != null && sceneId != null && !showCommentLoading && !commentsFailed &&
                diagnosticCommentEvidenceText(sceneId, comment.id, comment.receivedAt) != null) {
                val metadata = LinearLayout(this).apply { gravity = Gravity.CENTER_VERTICAL }
                metadata.addView(TextView(this).apply {
                    text = details
                    textSize = 12f
                    setTextColor(MUTED)
                }, LinearLayout.LayoutParams(0, -2, 1f))
                val copy = button("复制证据", false) {}.apply {
                    isEnabled = true
                    contentDescription = "复制该条弹幕证据 · $details"
                    setOnClickListener { view ->
                        val current = session ?: return@setOnClickListener
                        if (!view.isAttachedToWindow || commentPanel !== panel || recentComments !== comments ||
                            showCommentLoading || commentsFailed || !loggedIn || currentPage != "直播" ||
                            foregroundAuth.foregroundVisit == null || !api.isCurrent(scope) ||
                            !foregroundAuth.ownsLogin(scope) || api.installationRevoked || deviceId != localDevice ||
                            sceneIdentity(current).rememberedId(localDevice) != sceneId) return@setOnClickListener
                        val platformId = current.text("platform_session_id").takeIf { current.text("source") == "douyinlive" }
                            .orEmpty()
                        val evidence = diagnosticCommentEvidenceText(sceneId, comment.id, comment.receivedAt, platformId)
                            ?: return@setOnClickListener
                        val clipboard = getSystemService(ClipboardManager::class.java) ?: return@setOnClickListener
                        clipboard.setPrimaryClip(ClipData.newPlainText("弹幕证据", evidence))
                        Toast.makeText(this@MainActivity, "已复制该条弹幕证据", Toast.LENGTH_SHORT).show()
                    }
                }
                metadata.addView(copy, LinearLayout.LayoutParams(-2, dp(48)))
                panel.addView(metadata)
            } else if (details.isNotEmpty()) panel.description(details).textSize = 12f
            panel.description(comment.text).apply {
                setTextColor(INK)
                maxLines = 3
                ellipsize = TextUtils.TruncateAt.END
            }
            val action = when (comment.action) {
                "speak" -> "语音回复"
                "fallback" -> "兜底话术"
                "ignore" -> "不播报"
                else -> comment.action
            }
            val reason = commentReasonLabel(comment.reasonCode)
            val outcome = listOf(action, reason).filter(String::isNotEmpty).joinToString(" · ")
            if (outcome.isNotEmpty()) panel.description(outcome).textSize = 12f
            comment.evidence?.let { evidence ->
                val type = when (evidence.type) {
                    "faq" -> "问答"
                    "product_fact" -> "商品事实"
                    else -> evidence.type
                }
                val reference = listOf(type, evidence.product, evidence.topic, evidence.id,
                    if (evidence.revision.isEmpty()) "" else "版本 ${evidence.revision}",
                    if (evidence.selector == "deepseek") "DeepSeek 选择" else "")
                    .filter(String::isNotEmpty).joinToString(" · ")
                if (reference.isNotEmpty()) panel.description("依据  $reference").apply {
                    textSize = 12f
                    setTextIsSelectable(true)
                }
            }
        }
    }

    private fun commentDecisionLabel(decision: String) = when (decision) {
        "fallback" -> "待兜底处理"
        "shadow" -> "影子观察"
        "queued" -> "已排队"
        "duplicate_question" -> "重复问题，已跳过"
        "queue_full" -> "播报队列已满"
        "voice_unavailable" -> "暂时无法生成语音"
        "model_pending" -> "等待模型处理"
        "model_running" -> "模型处理中"
        else -> ""
    }

    private fun commentReasonLabel(reason: String) = when (reason) {
        "faq_match" -> "匹配已发布问答"
        "faq_withdrawn" -> "已发布问答已撤回"
        "product_fact_match" -> "匹配已发布商品事实"
        "ambiguous_faq" -> "匹配到多条问答"
        "ambiguous_fact" -> "匹配到多条商品事实"
        "fact_expired" -> "匹配的商品事实已到期"
        "comment_too_long" -> "评论过长，已记录"
        "no_match" -> "没有匹配的已审核内容"
        "source_unverified" -> "未能确认弹幕来源"
        "duplicate_question" -> "8 秒内已有相同问题的播报任务，本条仅记录"
        "shadow_mode" -> "影子观察"
        "queue_full" -> "播报队列已满"
        "voice_unavailable" -> "语音不可用"
        "tts_quota_exhausted" -> "今日语音调用额度已用完"
        "tts_quota_unavailable" -> "暂时无法核对语音调用额度"
        "model_selected" -> "模型选中已审回复"
        "model_observed" -> "模型建议已记录"
        "model_abstained" -> "模型未选出可用回复"
        "model_timeout" -> "模型处理超时"
        "model_unavailable" -> "模型服务不可用"
        "model_invalid_result" -> "模型结果无法验证"
        "model_forbidden" -> "房间未获模型处理授权"
        "model_sensitive_input" -> "评论含敏感内容，已跳过模型处理"
        "model_rate_limited" -> "达到模型处理频率限制"
        "model_quota_exhausted" -> "今日模型调用额度已用完"
        "model_quota_unavailable" -> "暂时无法核对模型调用额度"
        "model_evidence_changed" -> "回复依据已更新"
        "model_cancelled" -> "模型处理已取消"
        else -> protectedCommentReasonLabel(reason) ?: reason
    }

    private fun clearComments() {
        commentRequest++
        recentComments = null
        commentsLoading = false
        showCommentLoading = false
        commentsFailed = false
    }

    private fun updateStatus() {
        deviceStatus?.text = if (api.installationRevoked) INSTALLATION_REVOKED_MESSAGE else PlaybackStatus.description
        val route = usb.route()
        val usbVerified = VerifiedRoute.matches(route)
        routeStatus?.text = "USB 输出  ${route.label.ifEmpty { "未检测到" }}\nUSB 麦克风  " +
            (route.input?.productName?.toString() ?: "未检测到") +
            "\n回送测试  " + if (usbVerified) "已通过" else "待验证"
        refreshDeviceActions?.invoke(usbVerified)
        val active = session
        val phase = active?.text("status").orEmpty()
        val armedForCurrentScene = active?.let {
            val scene = PlaybackScene(it.text("id"), it.optLong("generation", -1L))
            scene.id.isNotEmpty() && scene.generation >= 0 && PlaybackStatus.allowsPlayback(scene)
        } == true
        val now = SystemClock.elapsedRealtime()
        val currentScene = active != null && phase !in terminalStates
        val localSceneUnconfirmed = active == null && needsLocalSceneRestore()
        val sceneStatusCurrent = !localSceneUnconfirmed && (!currentScene || currentSceneStatus.isRecent(now))
        currentPlaybackStatus?.let { status ->
            val snapshot = livePlayback
            val age = playbackRequestedAt?.let { now - it }
            val presentation = livePlaybackText(snapshot, active?.text("mode").orEmpty(), phase,
                PlaybackStatus.connected, armedForCurrentScene, age, sceneStatusCurrent)
            status.text = presentation.current
            playbackWaiting?.apply {
                visibility = if (presentation.waiting == null) View.GONE else View.VISIBLE
                val asOf = presentation.asOf?.let { DIAGNOSTIC_TIME.format(it.atZone(ZoneId.systemDefault())) }
                text = listOfNotNull(presentation.waiting, asOf?.let { "快照时间 $it" }).joinToString(" · ")
            }
            val receipt = deviceReceiptLabel(snapshot?.receiptStatus.orEmpty())
            val time = snapshot?.receiptAt?.let(::diagnosticTime)
            val receiptLabel = if (presentation.waiting == null && time != null) "最近已知设备回执" else "最近设备回执"
            playbackReceipt?.text = if (receipt != null && time != null) "$receiptLabel  $receipt · $time"
                else if (localSceneUnconfirmed) "最近设备回执  暂无法核对"
                else "最近设备回执  暂无记录"
        }
        val phaseLabel = when (phase) {
            "ready" -> "已准备"
            "starting" -> "正在核验开播与设备"
            "active" -> "正在助播"
            "paused" -> {
                val readyAt = active?.text("transfer_ready_at").orEmpty()
                when {
                    !sceneStatusCurrent || readyAt.isEmpty() -> "已暂停"
                    active != null && awaitingDeviceTransfer(active) -> diagnosticTime(readyAt)?.let { "已接手 · 旧设备停声保护至 $it" }
                        ?: "已接手 · 等待旧设备停声保护结束"
                    else -> "已接手 · 等待手动恢复"
                }
            }
            "stopping" -> "正在结束"
            "ended" -> "已结束"
            "failed" -> "场次启动失败"
            "interrupted" -> "场次中断"
            else -> when {
                restoringLocalScene -> "正在核对场次状态"
                needsLocalSceneRestore() -> "场次状态暂无法核对"
                else -> "尚未创建场次"
            }
        }
        val statusText = if (currentScene) currentSceneStatus.display(phaseLabel, now) {
            DIAGNOSTIC_TIME.format(it.atZone(ZoneId.systemDefault()))
        } else phaseLabel
        sessionStatus?.let { if (it.text != statusText) it.text = statusText }
        val recovery = active?.takeIf { sceneStatusCurrent }?.let {
            val guidanceText = localPlaybackRecovery(it.text("mode"), phase, armedForCurrentScene)
                ?: sceneRecoveryGuidance(phase, it.text("status_reason_code"))?.let { guidance ->
                    "原因  ${guidance.reason}\n核对  ${guidance.check}"
                }
            val confirmation = it.takeIf { phase == "ended" }?.let(::stopEvidence)?.let { "停声确认  ${it.label}" }
            listOfNotNull(confirmation, guidanceText).joinToString("\n")
        }.orEmpty()
        sessionRecovery?.apply {
            visibility = if (recovery.isEmpty()) View.GONE else View.VISIBLE
            if (text.toString() != recovery) text = recovery
        }
        refreshDiagnosticControls?.invoke()
    }

    private fun verifiedUsb(): Boolean = VerifiedRoute.matches(usb.route())

    private fun startDeviceProblem(attended: Boolean): String? {
        val connected = deviceId.isNotEmpty() && PlaybackStatus.connected
        return liveStartDeviceProblem(attended, connected, attended && verifiedUsb())
    }

    private fun showRevokedInstallation(): Boolean {
        if (!api.installationRevoked) return false
        clearRevokedLocalScene()
        render()
        return true
    }

    private fun clearRevokedLocalScene(): Boolean {
        if (!api.installationRevoked || session == null && api.lastSessionId.isEmpty() && pendingTransfer == null) return false
        pendingTransfer = null
        releaseLocalScene(INSTALLATION_REVOKED_MESSAGE)
        return true
    }

    private fun status(page: LinearLayout) {
        if (failure.isNotEmpty()) page.description(failure).setTextColor(ERROR)
        if (notice.isNotEmpty()) page.description(notice).setTextColor(ACCENT)
        if (busy) page.description(if (transferInFlight) "正在接手场次…" else "正在处理…")
    }

    private fun <T> submit(operation: () -> T, completed: (T) -> Unit) {
        if (busy) return
        pending()
        jobs.execute {
            val response = runCatching(operation)
            main.post {
                if (isDestroyed) return@post
                busy = false
                response.onSuccess(completed).onFailure { error ->
                    handleError(error)
                    render()
                }
            }
        }
    }

    private fun pending() {
        sceneStatusVersion++
        busy = true
        failure = ""
        notice = ""
        render()
    }

    private fun handleError(error: Throwable) {
        if (error is FactRequestFailure) {
            val rejection = error.original as? ApiError
            if (!factRoomIsCurrent(error.scope, error.room)) {
                if (rejection?.status == 401 && foregroundAuth.ownsLogin(error.scope) &&
                    api.loginScope == null && !api.hasCredentials) handleError(rejection)
                return
            }
            when {
                rejection?.status == 412 -> {
                    error.room.draft = error.room.draft?.copy(needsRefresh = true)
                    failure = "商品事实已从其他端更新。当前填写已保留，请读取最新版本后再保存。"
                }
                rejection?.status == 403 && rejection.code == "room_authorization_required" -> {
                    error.room.writeDenied = true
                    failure = "该直播间授权当前不可用。已保留填写内容，请刷新共享配置。"
                }
                else -> handleError(error.original)
            }
            return
        }
        if (error is FaqRequestFailure) {
            val rejection = error.original as? ApiError
            if (!faqEditorIsCurrent(error.scope, error.target, error.editor)) {
                if (rejection?.status == 401 && foregroundAuth.ownsLogin(error.scope) &&
                    api.loginScope == null && !api.hasCredentials) handleError(rejection)
                return
            }
            error.saved?.let { applyRoomFaq(error.editor, it, keepInput = true) }
            when {
                rejection?.status == 412 -> {
                    error.editor.draft = error.editor.draft.copy(needsRefresh = true)
                    failure = "问答已从其他端更新。当前填写已保留，请读取最新版本后再保存。"
                }
                rejection?.status == 403 && rejection.code == "room_authorization_required" -> {
                    error.editor.publishDenied = true
                    failure = "该直播间授权当前不可用。已保留填写内容，请刷新共享配置。"
                }
                else -> handleError(error.original)
            }
            return
        }
        if (error is ActivationOutcomeUnknown) {
            val current = session
            if (current != null && api.isCurrent(error.scope) && current.text("id") == error.sceneId) {
                if (current.text("mode") == "attended" && sceneUsesLocalDevice(deviceId, current.text("device_id"))) {
                    PlaybackService.disarm()
                    usb.stop()
                }
                failure = ACTIVATION_OUTCOME_UNKNOWN
            }
            return
        }
        if (error is ApiError && error.installationRevoked) {
            PlaybackService.stop()
            clearRevokedLocalScene()
            return
        }
        if (error is SessionConflict) {
            if (!api.isCurrent(error.scope) || session?.text("id") != error.sceneId) return
            if (error.code == "session_controller_changed") {
                releaseLocalScene()
                return
            }
            acceptSession(error.latest)
            currentActionKey = null
            if (error.code == "voice_unavailable") {
                failure = "默认音色不可用。$CHECK_DEFAULT_VOICE"
                return
            }
        }
        if (error is ApiError && error.status in listOf(401, 403) && (!api.hasCredentials || error.status == 401)) {
            PlaybackService.stop()
            api.clear()
            signOut()
        }
        if (error is NarrationRequestFailure) {
            if (handleSharedReadRevocation(error.scope, error.original) || !narrationCurrent(error.scope, error.editor)) return
            if (error.reading) error.editor.readFailed = true
            val rejection = error.original as? ApiError
            when {
                rejection?.status == 412 || rejection?.status == 409 -> {
                    failure = "讲解话术已从其他端更新。请重新打开所选商品。"
                }
                rejection?.status == 403 && rejection.code == "room_authorization_required" -> {
                    failure = "当前房间授权不可用。请同步共享配置。"
                }
                else -> handleError(error.original)
            }
            return
        }
        if (error is ApiError && error.status == 412) {
            failure = "共享内容已从其他端更新。请读取最新版本后确认。"
        } else {
            failure = error.message ?: "操作失败，请重试"
        }
    }

    private fun signOut() {
        passwordDialog?.dismiss()
        replyPreviewDialog?.dismiss()
        cancelLoopback()
        cancelVoicePreview()
        selectedPreviewVoice = ""
        previousDefaultVoice = ""
        voicePreviewMessage = ""
        diagnosticDialog?.dismiss()
        audioReadinessDialog?.dismiss()
        providerUsageDialog?.dismiss()
        startReadinessDialog?.dismiss()
        sceneEndDialog?.dismiss()
        roomDialog?.dismiss()
        transferDialog?.dismiss()
        loggedIn = false
        foregroundAuth.useLogin(null)
        deviceConnectionRequest = null
        listenerWrites.clear()
        checkedQualification = null
        passwordValue = ""
        deviceId = ""
        session = null
        livePlayback = null
        playbackRequestedAt = null
        currentSceneStatus = CurrentSceneStatus()
        liveViewEpoch++
        clearComments()
        config = null
        pendingModelMode = null
        captureModelModeSelection = null
        rooms = emptyList()
        firstRoomAvailable = null
        roomsReadFailed = false
        settingsReadFailed = false
        reloadOnForeground = false
        restoreOnForeground = false
        checkedLocalInstallation = null
        restoringLocalScene = false
        reloadSharedContentOnForeground = false
        faqRead.reset()
        voiceRead.reset()
        faqs = emptyList()
        voices = emptyList()
        faqScope = null
        faqRoom = null
        faqView = null
        faqEditors.clear()
        factView = null
        factRooms.useScope(null)
        narrationView = null
        narrationRooms.useScope(null)
        currentActionKey = null
        pendingTransfer = null
        transferInFlight = false
        createSessionKey = null
        selectedRoom = ""
        temporaryLiveRoom = null
        selectedMode = "shadow"
        selectedNarration = false
    }

    private fun confirm(title: String, message: String, action: () -> Unit) {
        AlertDialog.Builder(this).setTitle(title).setMessage(message)
            .setNegativeButton("返回", null).setPositiveButton("确认") { _, _ -> action() }.show()
    }

    override fun onRequestPermissionsResult(requestCode: Int, permissions: Array<out String>, results: IntArray) {
        super.onRequestPermissionsResult(requestCode, permissions, results)
        if (requestCode == NOTIFICATION_PERMISSION) {
            val request = deviceConnectionRequest
            val granted = Build.VERSION.SDK_INT < 33 ||
                checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) == PackageManager.PERMISSION_GRANTED
            if (request != null && granted) connectDevice(request)
            else if (request != null) {
                deviceConnectionRequest = null
                failure = "通知权限未开启，无法保证通知栏急停可见。请允许通知后重新连接设备。"
                render()
            }
        }
        if (requestCode == RECORD_PERMISSION) {
            val scope = api.loginScope
            if (!loopbackPermission.take(scope, foregroundAuth.foregroundVisit, PlaybackStatus.stopVersion.get()) ||
                busy || !loopbackPageVisible() || deviceChannelOpen() ||
                loggedIn && (scope == null || !foregroundAuth.ownsLogin(scope))) return
            val result = results.firstOrNull() ?: return
            if (result == PackageManager.PERMISSION_GRANTED) verifyUsbLoopback()
            else {
                failure = "请授予录音权限，以验证 USB 麦克风回送。"
                render()
            }
        }
    }

    private fun linear() = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
    private fun dp(value: Int) = (value * resources.displayMetrics.density + 0.5f).toInt()

    private fun rounded(fill: Int, radius: Int, border: Int? = null) = GradientDrawable().apply {
        setColor(fill)
        cornerRadius = dp(radius).toFloat()
        if (border != null) setStroke(dp(1), border)
    }

    private fun LinearLayout.heading(label: String, size: Int = 30) {
        addView(TextView(context).apply {
            text = label
            textSize = size.toFloat()
            typeface = Typeface.DEFAULT_BOLD
            setTextColor(INK)
            setPadding(0, dp(6), 0, dp(6))
        })
    }

    private fun LinearLayout.description(label: String): TextView =
        TextView(context).apply {
            text = label
            textSize = 14f
            setTextColor(MUTED)
            setLineSpacing(dp(3).toFloat(), 1f)
            setPadding(0, dp(5), 0, dp(8))
            this@description.addView(this)
        }

    private fun LinearLayout.card(): LinearLayout =
        linear().apply {
            background = rounded(Color.argb(222, 255, 255, 255), 24, Color.argb(160, 255, 255, 255))
            setPadding(dp(18), dp(16), dp(18), dp(16))
            elevation = dp(5).toFloat()
            this@card.addView(this, LinearLayout.LayoutParams(-1, -2).apply { topMargin = dp(16) })
        }

    private fun LinearLayout.field(label: String, value: String, placeholder: String,
                                   kind: Int = InputType.TYPE_CLASS_TEXT, lines: Int = 1): EditText {
        heading(label, 14)
        return EditText(context).apply {
            background = rounded(Color.argb(204, 255, 255, 255), 16, Color.argb(150, 255, 255, 255))
            setTextColor(INK)
            setHintTextColor(MUTED)
            inputType = if (lines > 1) kind or InputType.TYPE_TEXT_FLAG_MULTI_LINE else kind
            setText(value)
            hint = placeholder
            textSize = 16f
            minLines = lines
            setPadding(dp(12), dp(9), dp(12), dp(9))
            gravity = if (lines > 1) Gravity.TOP else Gravity.CENTER_VERTICAL
            minimumHeight = dp(48)
            elevation = dp(1).toFloat()
            this@field.addView(this, LinearLayout.LayoutParams(-1, -2))
        }
    }

    private fun LinearLayout.selector(values: List<String>, selected: Int): Spinner =
        Spinner(context).apply {
            background = rounded(Color.argb(204, 255, 255, 255), 16, Color.argb(150, 255, 255, 255))
            setPadding(dp(8), 0, dp(5), 0)
            adapter = ArrayAdapter(context, android.R.layout.simple_spinner_dropdown_item, values)
            setSelection(selected.coerceAtLeast(0))
            elevation = dp(1).toFloat()
            this@selector.addView(this, LinearLayout.LayoutParams(-1, dp(48)).apply { topMargin = dp(7) })
        }

    private fun LinearLayout.action(label: String, primary: Boolean = true,
                                    alwaysEnabled: Boolean = false, invoke: () -> Unit): Button {
        val action = button(label, primary, invoke).apply { if (alwaysEnabled) isEnabled = true }
        addView(action, LinearLayout.LayoutParams(-1, dp(48)).apply { topMargin = dp(9) })
        return action
    }

    private fun button(label: String, primary: Boolean, invoke: () -> Unit) = Button(this).apply {
        text = label
        isAllCaps = false
        textSize = 14f
        typeface = Typeface.DEFAULT_BOLD
        isEnabled = !busy
        setTextColor(if (primary) Color.WHITE else ACCENT)
        background = if (primary) gradientRounded(ACCENT, BUTTON_END, 24)
        else rounded(Color.argb(210, 255, 255, 255), 24, Color.argb(170, 255, 255, 255))
        backgroundTintList = null
        elevation = dp(if (primary) 4 else 2).toFloat()
        stateListAnimator = null
        setOnClickListener { invoke() }
    }

    private fun gradientRounded(start: Int, end: Int, radius: Int): GradientDrawable =
        GradientDrawable(GradientDrawable.Orientation.TL_BR, intArrayOf(start, end)).apply {
            cornerRadius = dp(radius).toFloat()
        }

    private class FaqEditor(var publishDenied: Boolean = false) {
        var id = ""
        var draft = FaqDraft()
        var saveKey: String? = null
        var withdrawKey: ActionKey? = null
    }
    private class FaqRequestFailure(val scope: LoginScope, val target: FaqRoomTarget, val editor: FaqEditor,
                                    val original: IOException, val saved: ApiReply? = null) : IOException(original.message, original)
    private data class RecentComment(val id: String, val text: String, val receivedAt: String, val decision: String,
                                     val action: String, val reasonCode: String, val evidence: CommentEvidence?)
    private data class CommentEvidence(val type: String, val id: String, val revision: String, val product: String,
                                       val topic: String, val selector: String)
    private class FactRoomEditor(val roomId: String, var label: String) {
        var items: List<JSONObject>? = null
        var draft: FactDraft? = null
        var requestKey: ActionKey? = null
        var writeDenied = false
    }
    private data class FactDraft(val form: FactForm, val saved: ApiReply? = null, val needsRefresh: Boolean = false)
    private data class FactForm(val product: String = "", val fact: String = "", val expiry: String = "") {
        companion object {
            fun from(item: JSONObject): FactForm =
                FactForm(item.text("product"), item.text("fact"), item.text("expires_at"))
        }
    }
    private data class ActionKey(val signature: String, val value: String)
    private data class DeviceConnectionRequest(val scope: LoginScope, val visit: Long, val stopVersion: Int,
                                               val requireVerifiedUsb: Boolean)
    private data class ListenerCheckDialog(val dialog: AlertDialog, val close: () -> Unit)
    private data class PasswordChangeAttempt(val failure: PasswordChangeFailure?, val loginEnded: Boolean)
    private data class VoicePreviewRequest(val voiceId: String, val userId: String, val workspaceId: String, val origin: String,
                                           val output: Int, val input: Int?, val stopVersion: Int) {
        fun matchesRoute(route: UsbRoute) = route.output?.id == output && route.input?.id == input
    }
    private data class DeviceTransferRequest(val sceneId: String, val roomLabel: String, val deviceId: String,
                                             val generation: Long, val key: String, val scope: LoginScope)
    private class SessionConflict(val latest: JSONObject, message: String, val code: String, val scope: LoginScope,
                                  val sceneId: String) : IOException(message)
    private class ActivationOutcomeUnknown(val scope: LoginScope, val sceneId: String) : IOException(ACTIVATION_OUTCOME_UNKNOWN)
    private class FactRequestFailure(val scope: LoginScope, val room: FactRoomEditor,
                                     val original: IOException) : IOException(original.message, original)
    private class NarrationRequestFailure(val scope: LoginScope, val editor: NarrationEditor, val reading: Boolean,
                                          val original: IOException) : IOException(original.message, original)
    private class SettingsWriteConflict(val key: String, val rejectedVoiceId: String?, val latest: ApiReply?) : IOException()

    companion object {
        private const val ACTIVATION_OUTCOME_UNKNOWN = "启动或恢复结果待核对。请查看场次状态后再操作。"
        private const val TRANSFER_WAIT_MESSAGE = "旧设备停声保护期尚未结束，请等待场次状态更新。"
        private const val NOTIFICATION_PERMISSION = 41
        private const val RECORD_PERMISSION = 42
        private val COMMENT_TIME = DateTimeFormatter.ofPattern("HH:mm:ss")
        private val DIAGNOSTIC_TIME = DateTimeFormatter.ofPattern("MM-dd HH:mm:ss.SSS")
        private val MODEL_MODES = listOf("off" to "关闭", "observe" to "仅记录", "assist" to "播报已审回复")
        private val FACT_LOCAL_TIME = DateTimeFormatter.ofPattern("uuuu-MM-dd HH:mm")
            .withResolverStyle(ResolverStyle.STRICT)
        private val terminalStates = terminalSceneStates
        private val INK = Color.rgb(15, 23, 42)
        private val ACCENT = Color.rgb(79, 70, 229)
        private val BUTTON_END = Color.rgb(37, 99, 235)
        private val MUTED = Color.rgb(71, 85, 105)
        private val BACKGROUND = Color.rgb(241, 245, 255)
        private val MINT = Color.rgb(232, 238, 255)
        private val LINE = Color.rgb(221, 230, 242)
        private val ERROR = Color.rgb(190, 57, 72)
    }
}
