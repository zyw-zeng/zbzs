package cn.zbzs.liveassistant

import android.app.Activity
import android.content.Intent
import android.media.AudioDeviceCallback
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.text.InputType
import android.view.Gravity
import android.view.View
import android.widget.Button
import android.widget.ImageButton
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import org.json.JSONObject
import java.io.IOException

/**
 * 极简三页结构：直播（绑定直播间 + 连评论源 + 助播送音）、商品（事实 → 知识库 → 话术 → 语音）和我的。
 *
 * 设计约束：
 * - 场次统一使用 `mode = attended`。
 * - 正式入口只保留直播、商品、我的三页。
 * - 只保留一个主操作按钮 + 明确的预检摘要，避免首屏堆叠。
 */
internal class MainActivity : Activity() {

    // ------------------------------------------------------------ 会话与配置
    private val api: LiveApi get() = AppState.api
    private var page = PAGE_LIVE
    private var busy = false
    private var busySince = 0L
    private var statusView: TextView? = null
    private val uiHandler = Handler(Looper.getMainLooper())
    private var failure = ""
    private var notice = ""

    private var username = ""
    private var password = ""
    private var address = ""
    private var rememberDevice = true

    private var settings: JSONObject? = null
    private var rooms: List<JSONObject> = emptyList()
    private var roomId = ""
    private var voiceLabel = ""
    private var deviceId = ""
    private var readiness: JSONObject? = null
    private var eligible: List<JSONObject> = emptyList()

    // ------------------------------------------------------------ 场次
    private var session: JSONObject? = null
    private var comments: List<JSONObject> = emptyList()
    private var polling = false
    private val pollHandler = Handler(Looper.getMainLooper())
    private val pollTick = object : Runnable {
        override fun run() {
            val current = session ?: return
            if (!api.canLogin) return
            val id = current.text("id")
            if (id.isEmpty()) return
            if (busy) {
                schedulePoll()
                return
            }
            submit({ api.call("GET", "app/sessions/$id") }) { reply ->
                if (session?.text("id") == id) {
                    session = reply.data
                    val refreshed = session
                    if (refreshed != null && terminalStatus(refreshed.text("status"))) {
                        stopPolling()
                    }
                    if (polling && !terminalStatus(reply.data.text("status"))) loadComments(id)
                    render()
                }
                if (polling) schedulePoll()
            }
        }
    }

    // ------------------------------------------------------------ USB / 送音
    private lateinit var usb: UsbAudio
    private var deviceCallback: AudioDeviceCallback? = null
    private var loopbackAttempt: UsbLoopbackVerification.Attempt? = null
    private var sourceCheck: RoomSourceCheckCancellation? = null

    private val product = ProductPage()
    private val profile = ProfilePage()

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        AppState.initialize(this)
        usb = UsbAudio(this)
        deviceCallback = usb.observe { render() }
        restoreSession()
    }

    override fun onDestroy() {
        stopPolling()
        uiHandler.removeCallbacks(busyTicker)
        deviceCallback?.let { usb.forget(it) }
        sourceCheck?.cancel()
        super.onDestroy()
    }

    override fun onResume() {
        super.onResume()
        if (session != null) startPolling()
        if (api.hasCredentials && api.user == null) restoreSession()
        // 从系统设置（悬浮窗授权）返回时刷新「我的」页状态
        if (page == PAGE_PROFILE && api.user != null) render()
    }

    override fun onStart() {
        super.onStart()
        // 回到前台就收起悬浮条
        OverlayService.stop(this)
    }

    override fun onStop() {
        stopPolling()
        // 退到后台时，只要有「场次」或「设备通道」在跑，就把状态条放出去
        val worthShowing = session?.let { !terminalStatus(it.text("status")) } == true ||
            PlaybackService.channelOpenOrStarting() ||
            PlaybackStatus.armed
        if (!isChangingConfigurations && worthShowing && OverlayService.canDraw(this) && OverlayService.enabled(this)) {
            OverlayService.start(this)
        }
        super.onStop()
    }

    // ------------------------------------------------------------ 会话恢复

    private var restoring = false

    private fun restoreSession() {
        if (restoring || busy) return
        if (!api.hasCredentials) {
            render()
            return
        }
        restoring = true
        submit({ api.restore() }) {
            restoring = false
            afterLogin()
        }
    }

    private fun afterLogin() {
        page = PAGE_LIVE
        product.reset()
        failure = ""
        notice = "已登录：" + (api.user?.text("workspace_name").orEmpty())
        loadConfiguration()
    }

    /** 登录后一次性拉齐：共享设置、房间列表、音色、本机安装登记。 */
    private fun loadConfiguration() {
        submit({
            val settingsReply = api.call("GET", "settings")
            val roomsReply = api.call("GET", "rooms?limit=100")
            val voiceReply = runCatching { api.call("GET", "voice-profiles") }.getOrNull()
            Triple(settingsReply.data, roomsReply.data, voiceReply?.data)
        }) { (settingsData, roomsData, voiceData) ->
            settings = settingsData
            rooms = roomsData.optJSONArray("items").objects()
            val preferred = settingsData.text("default_room_id")
            roomId = when {
                rooms.any { it.text("id") == preferred } -> preferred
                rooms.isNotEmpty() -> rooms.first().text("id")
                else -> ""
            }
            voiceLabel = voiceData?.optJSONArray("items").objects()
                ?.firstOrNull { it.text("id") == settingsData.text("voice_profile_id") }
                ?.text("label").orEmpty()
            product.onConfiguration(rooms, settingsData, voiceLabel)
            render()
            registerDevice()
        }
    }

    private fun registerDevice() {
        val scope = api.loginScope ?: return
        submit({ api.registerInstallation(scope) }) { id ->
            deviceId = id
            restoreCurrentScene()
            render()
        }
    }

    private fun restoreCurrentScene() {
        if (deviceId.isEmpty()) return
        submit({ api.call("GET", "app/sessions/current?device_id=$deviceId") }) { reply ->
            val restored = reply.data.optJSONObject("data") ?: reply.data
            session = restored.takeIf { !it.isNull("id") && it.text("id").isNotEmpty() }
            session?.let { startPolling() }
            render()
        }
    }

    // ------------------------------------------------------------ 渲染

    private fun render() {
        val root = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            background = AmbientBackdrop(Palette.BACKGROUND)
        }
        val scroll = ScrollView(this).apply {
            isFillViewport = true
            clipToPadding = false
        }
        val body = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(20), dp(24), dp(20), dp(28))
        }
        scroll.addView(body)
        root.addView(scroll, LinearLayout.LayoutParams(
            LinearLayout.LayoutParams.MATCH_PARENT, 0, 1f
        ))

        if (!api.canLogin || api.user == null && !api.hasCredentials) {
            loginPage(body)
        } else if (api.user == null) {
            body.heading("正在恢复登录…")
            body.muted(notice.ifEmpty { "请稍候" })
        } else {
            when (page) {
                PAGE_LIVE -> livePage(body)
                PAGE_PROFILE -> profilePage(body)
                else -> productPage(body)
            }
        }
        // 状态条固定在标签栏上方，避免长页面里提示跑到屏幕外看不到
        val statusBar = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(20), dp(4), dp(20), dp(6))
        }
        statusRows(statusBar)
        root.addView(statusBar)
        if (api.user != null) root.addView(tabs())
        setContentView(root)
    }

    private fun tabs(): View {
        val bar = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            setPadding(dp(12), dp(10), dp(12), dp(14))
            background = gradientStrip()
        }
        listOf(PAGE_LIVE to "直播", PAGE_PRODUCT to "商品", PAGE_PROFILE to "我的").forEach { (id, label) ->
            val active = page == id
            val button = Button(this).apply {
                text = label
                isAllCaps = false
                setTextSize(android.util.TypedValue.COMPLEX_UNIT_SP, 15f)
                typeface = android.graphics.Typeface.create("sans-serif", android.graphics.Typeface.BOLD)
                setTextColor(if (active) 0xFFFFFFFF.toInt() else Palette.MUTED_TAB)
                background = if (active) {
                    android.graphics.drawable.GradientDrawable(
                        android.graphics.drawable.GradientDrawable.Orientation.LEFT_RIGHT,
                        intArrayOf(Palette.ACCENT, Palette.ACCENT_END)
                    ).apply { cornerRadius = dp(20).toFloat() }
                } else {
                    android.graphics.drawable.ColorDrawable(0x00000000)
                }
                setOnClickListener {
                    if (page != id) {
                        page = id
                        failure = ""
                        render()
                    }
                }
            }
            bar.addView(button, LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f))
        }
        return bar
    }

    // ------------------------------------------------------------ 登录页

    private fun loginPage(body: LinearLayout) {
        body.heading("直播助手", 28)
        body.muted("登录后绑定直播间、连接评论源，并在商品页生成话术与语音。")

        body.card().let { card ->
            card.heading("商户登录", 18)
            if (BuildConfig.DEBUG) {
                val hint = if (api.origin.isEmpty()) "http://127.0.0.1:8010" else api.origin
                address = address.ifEmpty { hint }
                card.field("服务地址", address, "http://127.0.0.1:8010").apply {
                    setOnFocusChangeListener { _, focused -> if (!focused) address = text.toString().trim() }
                }
            } else {
                card.muted("服务地址：${api.origin}")
            }
            val user = card.field("账号", username, "请输入商户账号")
            val pass = card.field("密码", password, "请输入密码", InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_PASSWORD)
            val passRow = LinearLayout(this).apply {
                orientation = LinearLayout.HORIZONTAL
                gravity = Gravity.CENTER_VERTICAL
            }
            (pass.parent as? LinearLayout)?.removeView(pass)
            passRow.addView(pass, LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f))
            val showPassword = ImageButton(this).apply {
                contentDescription = "显示密码"
                setImageResource(android.R.drawable.ic_menu_view)
                setColorFilter(Palette.ACCENT)
                background = android.graphics.drawable.ColorDrawable(0x00000000)
                setOnClickListener {
                    val visible = pass.inputType and InputType.TYPE_MASK_VARIATION ==
                        InputType.TYPE_TEXT_VARIATION_VISIBLE_PASSWORD
                    pass.inputType = if (visible) {
                        InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_PASSWORD
                    } else {
                        InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_VISIBLE_PASSWORD
                    }
                    pass.setSelection(pass.text.length)
                    contentDescription = if (visible) "显示密码" else "隐藏密码"
                }
            }
            passRow.addView(showPassword, LinearLayout.LayoutParams(dp(52), dp(52)))
            card.addView(passRow)
            card.checkbox("记住本机", rememberDevice) { rememberDevice = it }
            card.action("登录", primary = true, enabled = !busy) {
                username = user.text.toString().trim()
                password = pass.text.toString()
                val target = if (BuildConfig.DEBUG) address else ""
                submit({ api.login(username, password, target, rememberDevice) }) { afterLogin() }
            }
            body.addView(card)
        }

        body.card().let { card ->
            card.heading("本机 USB 音频", 18)
            card.muted("正式开播前需要先确认 USB 音频设备已就绪。登录后可在此页完成回送验证。")
            body.addView(card)
        }
    }

    // ------------------------------------------------------------ 直播页

    private fun livePage(body: LinearLayout) {
        body.heading("直播")
        body.muted("先绑定直播间并确认评论源可用，再开始助播。")

        roomCard(body)
        sourceCard(body)
        playbackCard(body)
        sceneCard(body)
        commentCard(body)
    }

    private fun roomCard(body: LinearLayout) {
        val card = addCard(body)
        card.heading("绑定直播间", 18)
        val room = currentRoom()
        if (room == null) {
            card.muted("还没有绑定任何直播间。")
        } else {
            card.muted("${room.text("label")} · ${room.text("room_key")}")
            card.pill(
                if (room.optBoolean("allow_playback")) "已授权助播" else "未授权助播",
                if (room.optBoolean("allow_playback")) Palette.SUCCESS else Palette.DANGER
            )
            if (rooms.size > 1) {
                val labels = rooms.map { it.text("label").ifEmpty { it.text("room_key") } }
                val selected = rooms.indexOfFirst { it.text("id") == roomId }.coerceAtLeast(0)
                card.selector(labels, selected).onItemSelectedListener = simpleSelected { position ->
                    roomId = rooms[position].text("id")
                    session = null
                    stopPolling()
                    render()
                }
            }
        }

        card.divider()
        card.muted("粘贴抖音直播间链接或房间号，后端会校验直播状态并自动授权。")
        val link = card.field("直播间链接 / 房间号", "", "https://live.douyin.com/123456789")
        card.action("连接并绑定", primary = true, enabled = !busy) {
            val value = link.text.toString().trim()
            if (value.isEmpty()) {
                failure = "请填写直播间链接或房间号"
                render()
                return@action
            }
            submit({ api.call("POST", "rooms/connect", json("link" to value)) }) {
                failure = ""
                notice = "直播间已绑定"
                loadConfiguration()
            }
        }

        card.divider()
        card.muted("或者从「已授权但未绑定」的房间里直接选一个（运维已录入授权的场景）。")
        card.action("读取可绑定房间", primary = false, enabled = !busy) {
            submit({ api.call("GET", "rooms/eligible?limit=50") }) { reply ->
                eligible = reply.data.optJSONArray("items").objects()
                notice = if (eligible.isEmpty()) "没有可绑定的房间" else "发现 ${eligible.size} 个可绑定房间"
                render()
            }
        }
        eligible.forEach { item ->
            card.muted("${item.text("room_key")} · 可助播 ${item.optBoolean("allow_playback")}")
            card.action("绑定这个", primary = false, enabled = !busy) {
                val key = item.text("room_key")
                if (key.isEmpty()) return@action
                submit({
                    api.call(
                        "POST", "rooms",
                        json("room_key" to key, "label" to "直播间 $key", "prefer_as_default" to true),
                        idempotencyKey = java.util.UUID.randomUUID().toString(),
                    )
                }) {
                    failure = ""
                    notice = "已绑定 $key"
                    eligible = emptyList()
                    loadConfiguration()
                }
            }
        }
    }

    private fun sourceCard(body: LinearLayout) {
        val card = addCard(body)
        card.heading("评论插件", 18)
        val room = currentRoom()
        if (room == null) {
            card.muted("请先绑定直播间。")
            return
        }
        card.muted("检查评论源是否已接入并能在 10 秒内收到一条真实弹幕。")
        readiness?.let { ready ->
            val checks = ready.optJSONObject("checks")
            val source = checks?.let { it.opt("source") }
            val label = when (source) {
                is JSONObject -> source.text("status")
                is String -> source
                else -> ""
            }
            if (label.isNotEmpty()) card.caption("开播自检 · 评论源：$label")
        }
        card.action("检查弹幕接入", primary = false, enabled = !busy) {
            val scope = api.loginScope ?: return@action
            val cancellation = api.newRoomSourceCheck()
            sourceCheck = cancellation
            submit({ api.checkRoomSource(room.text("id"), scope, cancellation) }) { reply ->
                val probe = reply.data.opt("source_probe").code()
                val observation = reply.data.opt("source_observation").code()
                failure = ""
                notice = "评论源：" + probeLabel(probe) + "；观察：" + observationLabel(observation)
                render()
            }
        }
        card.action("重新读取开播自检", primary = false, enabled = !busy) {
            val id = room.text("id")
            submit({
                api.call("GET", "app/rooms/$id/start-readiness?mode=attended&device_id=$deviceId")
            }) { reply ->
                readiness = reply.data
                render()
            }
        }
    }

    private fun playbackCard(body: LinearLayout) {
        val card = addCard(body)
        card.heading("USB 送音", 18)
        val route = usb.route()
        card.muted(
            if (route.output == null) "未检测到 USB 音频输出"
            else "输出：${route.output.productName}"
        )
        val verified = route.output != null && VerifiedRoute.matches(route)
        card.pill(
            when {
                route.output == null -> "未接入"
                verified -> "回送已验证"
                else -> "回送待验证"
            },
            when {
                route.output == null -> Palette.DANGER
                verified -> Palette.SUCCESS
                else -> Palette.WARNING
            }
        )
        card.action("验证 USB 麦克风回送", primary = false, enabled = !busy && route.output != null) {
            // AudioRecord 需要运行时录音权限，没授权会直接抛 SecurityException
            ensurePermissions(listOf(android.Manifest.permission.RECORD_AUDIO)) {
                val current = usb.route()
                val attempt = VerifiedRoute.begin(current)
                loopbackAttempt = attempt
                submit({
                    usb.verifyLoopback(current) { true }
                    true
                }) {
                    val verified = VerifiedRoute.complete(attempt, usb.route())
                    notice = if (verified) "USB 回送验证通过" else "USB 路由在验证期间发生变化，请重新验证"
                    if (!verified) failure = notice
                    render()
                }
            }
        }
        card.action(
            if (PlaybackService.channelOpenOrStarting()) "关闭设备通道" else "打开设备通道",
            primary = false,
            enabled = !busy && deviceId.isNotEmpty()
        ) {
            if (PlaybackService.channelOpenOrStarting()) {
                PlaybackService.stop()
                notice = "设备通道已关闭"
                render()
            } else {
                // 通知权限被拒也能开前台服务，只是通知不可见，所以拒绝后继续
                ensurePermissions(notificationPermissions(), proceedOnDenied = true) {
                    openDeviceChannel()
                }
            }
        }
        card.action("播放测试音", primary = false, enabled = !busy && route.output != null) {
            submit({
                usb.play(Pcm.testTone(), { true })
                true
            }) { notice = "测试音已送完" ; render() }
        }
        val notifyGranted = checkSelfPermission(android.Manifest.permission.POST_NOTIFICATIONS) ==
            android.content.pm.PackageManager.PERMISSION_GRANTED
        card.caption("通知栏权限：" + if (notifyGranted) "已允许" else "未允许（通知栏急停将不可用）")
    }

    private fun sceneCard(body: LinearLayout) {
        val card = addCard(body)
        card.heading("助播", 18)
        val room = currentRoom()
        val current = session
        if (current == null) {
            card.muted(if (room == null) "请先绑定直播间。" else "尚未开始场次。")
            card.caption(
                "送音前置：" +
                    (if (PlaybackStatus.connected) "设备通道已连接" else "设备通道未连接") + " · " +
                    (if (VerifiedRoute.matches(usb.route())) "USB 回送已验证" else "USB 回送未验证")
            )
            card.action("开始助播", primary = true, enabled = !busy && room != null) {
                startSession(room!!.text("id"))
            }
        } else {
            card.muted("状态：${statusLabel(current.text("status"))}")
            current.text("status_reason_code").takeIf { it.isNotEmpty() }?.let { card.caption("原因：$it") }
            current.optJSONObject("playback")?.let { playback ->
                card.caption(
                    "待播 ${playback.optInt("pending_tasks", 0)} 条" +
                        playback.text("last_receipt_status").takeIf { it.isNotEmpty() }?.let { " · 回执 $it" }.orEmpty()
                )
            }
            when (current.text("status")) {
                "active" -> {
                    card.action(
                        if (current.optBoolean("narration_enabled")) "关闭商品讲解" else "开启商品讲解",
                        primary = false, enabled = !busy,
                    ) { control(if (current.optBoolean("narration_enabled")) "narration_off" else "narration_on") }
                    card.action("暂停助播", primary = false, enabled = !busy) { control("pause") }
                    card.action("结束助播", primary = false, danger = true, enabled = !busy) { control("stop") }
                }
                "paused" -> {
                    card.action("继续助播", primary = true, enabled = !busy) { control("resume") }
                    card.action("结束助播", primary = false, danger = true, enabled = !busy) { control("stop") }
                }
                "starting" -> card.muted("正在确认开场…")
                else -> {
                    card.muted("场次已结束。")
                    card.action("结束并清理", primary = false, danger = true, enabled = !busy) { control("stop") }
                }
            }
        }
        readiness?.optJSONObject("checks")?.let { checks ->
            card.divider()
            card.caption("开播自检")
            listOf("room_authorization", "source", "timestamp", "worker", "tts", "voice", "device").forEach { key ->
                val value = checks.opt(key)
                val text = when (value) {
                    is JSONObject -> value.text("status")
                    is String -> value
                    null -> ""
                    else -> value.toString()
                }
                if (text.isNotEmpty()) card.caption("· $key：$text")
            }
        }
    }

    private fun commentCard(body: LinearLayout) {
        if (session == null) return
        val card = addCard(body)
        card.heading("最近弹幕", 18)
        if (comments.isEmpty()) {
            card.muted("还没有收到弹幕。")
        } else {
            comments.take(8).forEach { comment ->
                card.muted("「${comment.text("text").take(60)}」")
                card.caption(
                    "${comment.text("decision")} / ${comment.text("action")}" +
                        comment.text("reason_code").takeIf { it.isNotEmpty() }?.let { " · $it" }.orEmpty()
                )
            }
        }
        if (BuildConfig.DEBUG) {
            card.divider()
            val input = card.field("联调弹幕（仅本地 fixture）", "", "输入一条测试弹幕")
            card.action("注入测试弹幕", primary = false, enabled = !busy) {
                val id = session?.text("id") ?: return@action
                val text = input.text.toString().trim()
                if (text.isEmpty()) return@action
                submit({ api.call("POST", "app/sessions/$id/fixture-comments", json("text" to text)) }) {
                    notice = "测试弹幕已注入"
                    loadComments(id)
                }
            }
        }
    }

    // ------------------------------------------------------------ 场次操作

    private fun startSession(targetRoomId: String) {
        if (deviceId.isEmpty()) {
            failure = "本机尚未完成设备登记"
            render()
            return
        }
        // 送音依赖：设备通道已连接 + USB 回送已验证。
        // PlaybackService.arm() 在服务未运行时会静默失败，必须先拦住。
        if (!PlaybackStatus.connected) {
            failure = "设备通道未连接。请先在「USB 送音」里打开设备通道，连接成功后再开始助播。"
            render()
            return
        }
        if (!VerifiedRoute.matches(usb.route())) {
            failure = "USB 回送尚未验证。请先完成「验证 USB 麦克风回送」。"
            render()
            return
        }
        PlaybackService.disarm()
        val approval = PlaybackStatus.captureApproval(true)
        submit({
            val created = api.call(
                "POST", "app/sessions",
                json(
                    "room_id" to targetRoomId,
                    "device_id" to deviceId,
                    "mode" to "attended",
                    "narration_enabled" to false,
                ),
                idempotencyKey = java.util.UUID.randomUUID().toString(),
            )
            val id = created.data.text("id")
            val generation = created.data.optLong("generation", 0L)
            val started = api.call(
                "POST", "app/sessions/$id/controls",
                json("action" to "start", "expected_generation" to generation),
                idempotencyKey = java.util.UUID.randomUUID().toString(),
            )
            started.data
        }) { data ->
            session = data
            val id = data.text("id")
            val generation = data.optLong("generation", 0L)
            if (id.isNotEmpty() && PlaybackStatus.matchesApproval(approval)) {
                PlaybackService.arm(deviceId, PlaybackScene(id, generation), approval)
            } else if (id.isNotEmpty()) {
                failure = "开播期间本机状态已变化，未自动开始送音，请重新检查设备后重试"
            }
            notice = "已开始助播"
            startPolling()
            loadComments(id)
            render()
        }
    }

    private fun control(action: String) {
        val current = session ?: return
        val id = current.text("id")
        val generation = current.optLong("generation", 0L)
        submit({
            api.call(
                "POST", "app/sessions/$id/controls",
                json("action" to action, "expected_generation" to generation),
                idempotencyKey = java.util.UUID.randomUUID().toString(),
            ).data
        }) { data ->
            session = data
            when (action) {
                "stop" -> {
                    PlaybackService.stop()
                    stopPolling()
                }
                "pause" -> PlaybackService.disarm()
                "resume" -> PlaybackService.arm(
                    deviceId,
                    PlaybackScene(id, data.optLong("generation", generation)),
                    PlaybackStatus.captureApproval(true),
                )
            }
            notice = "已${
                when (action) {
                    "pause" -> "暂停"
                    "resume" -> "继续"
                    else -> "结束"
                }
            }"
            render()
        }
    }

    private fun startPolling() {
        if (polling) return
        polling = true
        pollHandler.postDelayed(pollTick, POLL_MS)
    }

    private fun schedulePoll() {
        if (!polling) return
        pollHandler.removeCallbacks(pollTick)
        pollHandler.postDelayed(pollTick, POLL_MS)
    }

    private fun stopPolling() {
        polling = false
        pollHandler.removeCallbacks(pollTick)
    }

    private fun loadComments(sessionId: String) {
        if (sessionId.isEmpty()) return
        submit({ api.call("GET", "app/sessions/$sessionId/comments?limit=20") }) { reply ->
            if (session?.text("id") == sessionId) {
                comments = reply.data.optJSONArray("items").objects()
                render()
            }
        }
    }

    // ------------------------------------------------------------ 商品页

    private fun productPage(body: LinearLayout) {
        product.render(this, body)
    }

    private fun profilePage(body: LinearLayout) {
        profile.render(this, body)
    }

    // ------------------------------------------------------------ 供「我的」页调用

    internal fun userJson(): JSONObject? = api.user

    internal fun settingsJson(): JSONObject? = settings

    internal fun voiceName(): String = voiceLabel

    internal fun roomCount(): Int = rooms.size

    internal fun originText(): String = api.origin

    internal fun deviceIdText(): String = deviceId

    internal fun deviceLabel(): String = android.os.Build.MODEL

    internal fun openOverlaySettings() {
        val intent = Intent(
            android.provider.Settings.ACTION_MANAGE_OVERLAY_PERMISSION,
            android.net.Uri.parse("package:$packageName"),
        )
        runCatching { startActivity(intent) }.onFailure {
            failure = "无法打开悬浮窗授权页面，请到系统设置里手动允许"
            render()
        }
    }

    internal fun signOut() {
        submit({
            runCatching { api.logout() }
            PlaybackService.stop()
            OverlayService.stop(this)
            api.clear()
            true
        }) {
            session = null
            rooms = emptyList()
            roomId = ""
            deviceId = ""
            settings = null
            readiness = null
            eligible = emptyList()
            comments = emptyList()
            product.reset()
            failure = ""
            notice = "已退出登录"
            page = PAGE_LIVE
            stopPolling()
            render()
        }
    }

    // ------------------------------------------------------------ 供商品页调用的宿主能力

    internal fun isBusy(): Boolean = busy

    // ------------------------------------------------------------ 运行时权限

    private var pendingAction: (() -> Unit)? = null
    private var pendingProceedOnDenied = false

    private fun notificationPermissions(): List<String> =
        if (android.os.Build.VERSION.SDK_INT >= 33) {
            listOf(android.Manifest.permission.POST_NOTIFICATIONS)
        } else {
            emptyList()
        }

    /** 缺权限就申请；全部已有则直接执行。 */
    private fun ensurePermissions(
        permissions: List<String>,
        proceedOnDenied: Boolean = false,
        action: () -> Unit,
    ) {
        val missing = permissions.filter {
            checkSelfPermission(it) != android.content.pm.PackageManager.PERMISSION_GRANTED
        }
        if (missing.isEmpty()) {
            action()
            return
        }
        pendingAction = action
        pendingProceedOnDenied = proceedOnDenied
        requestPermissions(missing.toTypedArray(), PERMISSION_REQUEST)
    }

    /** 悬浮窗等场景：只提示，不因为通知权限被拒而阻塞。 */
    internal fun ensureNotifications(action: () -> Unit) =
        ensurePermissions(notificationPermissions(), proceedOnDenied = true, action = action)

    override fun onRequestPermissionsResult(
        requestCode: Int,
        permissions: Array<out String>,
        grantResults: IntArray,
    ) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults)
        if (requestCode != PERMISSION_REQUEST) return
        val action = pendingAction
        val proceed = pendingProceedOnDenied
        pendingAction = null
        pendingProceedOnDenied = false
        val denied = permissions.filterIndexed { index, _ ->
            grantResults.getOrNull(index) != android.content.pm.PackageManager.PERMISSION_GRANTED
        }
        if (denied.isNotEmpty()) {
            failure = "已被拒绝的权限：" + denied.joinToString { it.substringAfterLast('.') }
        }
        if (denied.isEmpty() || proceed) action?.invoke() else pendingAction = null
        render()
    }

    private fun openDeviceChannel() {
        val scope = api.loginScope ?: return
        if (!PlaybackService.start(this, deviceId, scope, PlaybackStatus.stopVersion.get())) {
            failure = "设备通道启动失败"
            render()
            return
        }
        notice = "正在连接设备通道…"
        render()
        pollChannelStatus(0)
    }

    /** 设备通道连接是异步的，连上后刷新一次界面状态。 */
    private fun pollChannelStatus(attempt: Int) {
        if (attempt >= 10) return
        uiHandler.postDelayed({
            if (PlaybackStatus.connected) {
                notice = "设备通道已连接"
                render()
            } else if (attempt < 9) {
                pollChannelStatus(attempt + 1)
            } else {
                failure = "设备通道连接超时，请检查网络后重试"
                render()
            }
        }, 1200L)
    }

    internal fun selectorListener(block: (Int) -> Unit): android.widget.AdapterView.OnItemSelectedListener =
        simpleSelected(block)

    /** 把服务端返回的 wav 送到 USB 音频输出。 */
    internal fun playPcm(bytes: ByteArray) {
        val pcm = runCatching { Pcm.fromWav(bytes) }.getOrElse {
            throw IOException("音频格式无法解析")
        }
        usb.play(pcm, { true })
    }

    // ------------------------------------------------------------ 状态行

    private fun statusRows(body: LinearLayout) {
        statusView = null
        if (busy) {
            statusView = body.textView("处理中…", 13f, Palette.ACCENT)
        }
        if (failure.isNotEmpty()) {
            body.textView(failure, 13.5f, Palette.DANGER)
        } else if (notice.isNotEmpty()) {
            body.textView(notice, 13.5f, Palette.ACCENT)
        }
    }

    private val busyTicker = object : Runnable {
        override fun run() {
            if (!busy) return
            val seconds = (android.os.SystemClock.elapsedRealtime() - busySince) / 1000
            statusView?.text = "处理中… ${seconds}s"
            uiHandler.postDelayed(this, 1000)
        }
    }

    private fun addCard(body: LinearLayout): LinearLayout = cardView(false).also {
        it.layoutParams = LinearLayout.LayoutParams(
            LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT
        ).apply { topMargin = dp(14) }
        body.addView(it)
    }

    private fun currentRoom(): JSONObject? = rooms.firstOrNull { it.text("id") == roomId }

    // ------------------------------------------------------------ 请求封装

    internal fun <T> request(operation: () -> T, completed: (T) -> Unit = {}) =
        submit(operation, completed)

    internal fun rerender() = render()

    internal fun fail(message: String) {
        failure = message
        notice = ""
        render()
    }

    internal fun succeed(message: String) {
        failure = ""
        notice = message
    }

    private fun <T> submit(operation: () -> T, completed: (T) -> Unit = {}) {
        if (busy) return
        busy = true
        busySince = android.os.SystemClock.elapsedRealtime()
        failure = ""
        render()
        uiHandler.removeCallbacks(busyTicker)
        uiHandler.postDelayed(busyTicker, 1000)
        Thread {
            val result = runCatching { operation() }
            runOnUiThread {
                busy = false
                uiHandler.removeCallbacks(busyTicker)
                result.onSuccess(completed).onFailure { handleError(it) }
                if (result.isFailure) render()
            }
        }.start()
    }

    private fun handleError(error: Throwable) {
        restoring = false
        failure = when (error) {
            is ApiError -> when (error.status) {
                401 -> "登录已过期，请重新登录"
                403 -> error.message ?: "没有权限"
                404 -> error.message ?: "资源不存在"
                409 -> error.message ?: "状态冲突，请刷新后重试"
                412 -> "内容已被其他端修改，请刷新后重试"
                428 -> "缺少必要的请求头（内部错误）"
                else -> error.message ?: "请求失败（${error.status}）"
            }
            is IOException -> error.message ?: "网络不可用"
            else -> error.message ?: error.javaClass.simpleName
        }
        if (error is ApiError && error.status == 401) {
            api.clear()
            stopPolling()
            session = null
        }
        notice = ""
    }

    // ------------------------------------------------------------ 小工具

    private fun statusLabel(status: String): String = when (status) {
        "starting" -> "开场确认中"
        "active" -> "正在助播"
        "paused" -> "已暂停"
        "stopping" -> "正在停声"
        "ended" -> "已结束"
        else -> status
    }

    private fun probeLabel(code: String): String = when (code) {
        "online" -> "已核对抖音场次在线"
        "offline" -> "直播间离线"
        "account_no_room" -> "账号下未找到直播间"
        "not_found" -> "未找到该直播间"
        "fixture" -> "本地联调模拟源"
        "not_configured" -> "服务端未配置评论源"
        "unavailable" -> "评论源暂不可用"
        "unknown" -> "状态待核对"
        else -> code
    }

    private fun observationLabel(code: String): String = when (code) {
        "received" -> "已收到真实弹幕"
        "no_comment" -> "10 秒内未收到弹幕"
        "unverified_comment" -> "收到待核对的弹幕"
        "not_confirmed" -> "未确认连接到本场次"
        "connection_closed" -> "观察连接已断开"
        "not_checked" -> "本次未进入弹幕观察"
        "unavailable" -> "观察暂不可用"
        else -> code
    }

    private fun terminalStatus(status: String) = status in setOf("ended", "stopping")

    private fun gradientStrip() = android.graphics.drawable.GradientDrawable().apply {
        setColor(0xFFFFFFFF.toInt())
        setStroke(dp(1), Palette.LINE)
        cornerRadius = dp(18).toFloat()
    }

    private fun simpleSelected(block: (Int) -> Unit) = object : android.widget.AdapterView.OnItemSelectedListener {
        private var first = true
        override fun onItemSelected(parent: android.widget.AdapterView<*>?, view: View?, position: Int, id: Long) {
            if (first) {
                first = false
                return
            }
            block(position)
        }

        override fun onNothingSelected(parent: android.widget.AdapterView<*>?) = Unit
    }

    private fun org.json.JSONArray?.objects(): List<JSONObject> {
        if (this == null) return emptyList()
        return (0 until length()).mapNotNull { optJSONObject(it) }
    }

    private fun Any?.code(): String = when (this) {
        null -> "-"
        is JSONObject -> text("status").ifEmpty { toString() }
        else -> toString()
    }

    private companion object {
        const val PAGE_LIVE = "live"
        const val PAGE_PRODUCT = "product"
        const val PAGE_PROFILE = "profile"
        const val PERMISSION_REQUEST = 1001
        const val POLL_MS = 1800L
    }
}
