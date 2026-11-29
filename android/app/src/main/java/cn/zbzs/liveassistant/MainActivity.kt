package cn.zbzs.liveassistant

import android.Manifest
import android.app.Activity
import android.app.AlertDialog
import android.content.pm.PackageManager
import android.content.res.ColorStateList
import android.graphics.Color
import android.graphics.Typeface
import android.graphics.drawable.GradientDrawable
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.text.InputType
import android.text.TextUtils
import android.view.Gravity
import android.view.inputmethod.InputMethodManager
import android.widget.ArrayAdapter
import android.widget.Button
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.Spinner
import android.widget.TextView
import org.json.JSONObject
import java.io.IOException
import java.net.URLEncoder
import java.time.Instant
import java.time.ZoneId
import java.time.format.DateTimeFormatter
import java.util.UUID
import java.util.concurrent.Executors

class MainActivity : Activity() {
    private val main = Handler(Looper.getMainLooper())
    private val jobs = Executors.newSingleThreadExecutor()
    private val commentJobs = Executors.newSingleThreadExecutor()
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
    private var rooms = listOf<JSONObject>()
    private var voices = listOf<JSONObject>()
    private var faqs = listOf<JSONObject>()
    private var session: JSONObject? = null
    private var selectedRoom = ""
    private var selectedMode = "shadow"
    private var editingFaq = ""
    private var draft: FaqDraft? = null
    private var serverAddress = ""
    private var usernameValue = ""
    private var passwordValue = ""
    private var currentActionKey: ActionKey? = null
    private var draftKey: String? = null
    private var createSessionKey: ActionKey? = null
    private var deviceStatus: TextView? = null
    private var sessionStatus: TextView? = null
    private var routeStatus: TextView? = null
    private var commentPanel: LinearLayout? = null
    private var recentComments: List<RecentComment>? = null
    private var commentRequest = 0
    private var commentsLoading = false
    private var showCommentLoading = false
    private var commentsFailed = false
    @Volatile private var trialAllowed = false
    private var refreshingSession = false

    private val statusPoll = object : Runnable {
        override fun run() {
            updateStatus()
            val available = session
            if (loggedIn && !busy && !refreshingSession && available != null &&
                currentPage == "直播" && available.text("status") !in terminalStates
            ) {
                refreshingSession = true
                jobs.execute {
                    val result = runCatching {
                        api.call("GET", "app/sessions/${available.text("id")}").data
                    }
                    main.post {
                        refreshingSession = false
                        if (isDestroyed || busy || session !== available) return@post
                        result.onSuccess { updated ->
                            val changed = session?.text("status") != updated.text("status")
                            acceptSession(updated)
                            if (changed) render()
                            refreshComments()
                        }.onFailure { error ->
                            if (error is ApiError && (error.status == 401 || error.status == 403)) {
                                handleError(error)
                                render()
                            }
                        }
                    }
                }
            }
            main.postDelayed(this, 1800)
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        AppState.initialize(this)
        usb = UsbAudio(this)
        serverAddress = api.origin
        render()
        if (api.hasCredentials) submit({ api.restore() }) {
            loggedIn = true
            reload()
        }
    }

    override fun onStart() {
        super.onStart()
        main.post(statusPoll)
    }

    override fun onStop() {
        main.removeCallbacks(statusPoll)
        trialAllowed = false
        usb.stop()
        super.onStop()
    }

    override fun onDestroy() {
        jobs.shutdown()
        commentJobs.shutdownNow()
        super.onDestroy()
    }

    private fun render() {
        val background = linear().apply { setBackgroundColor(BACKGROUND) }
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
        routeStatus = null
        commentPanel = null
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
                setBackgroundColor(BACKGROUND)
                listOf("直播", "回复", "设备", "我的").forEach { tab ->
                    val item = button(tab, currentPage == tab) {
                        failure = ""
                        notice = ""
                        currentPage = tab
                        render()
                        if (tab == "直播") refreshComments()
                    }
                    addView(item, LinearLayout.LayoutParams(0, dp(45), 1f).apply { setMargins(dp(3), 0, dp(3), 0) })
                }
            })
        } else if (localDiagnostics) {
            devicePage(page)
            page.action("返回登录", false) {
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
        val server = page.field("服务地址", serverAddress, "https://服务地址", InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_URI)
        val username = page.field("账号", usernameValue, "请输入商户账号")
        val password = page.field("密码", passwordValue, "请输入密码",
            InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_PASSWORD)
        page.action(if (busy) "正在连接…" else "登录") {
            serverAddress = server.text.toString()
            usernameValue = username.text.toString().trim()
            passwordValue = password.text.toString()
            if (usernameValue.isEmpty() || passwordValue.isEmpty()) {
                failure = "请输入商户账号和密码"
                render()
                return@action
            }
            getSystemService(InputMethodManager::class.java).hideSoftInputFromWindow(password.windowToken, 0)
            submit({
                api.login(serverAddress, usernameValue, passwordValue)
            }) {
                passwordValue = ""
                loggedIn = true
                currentPage = "直播"
                reload()
            }
        }
        page.action("离线 USB 自检", false) {
            serverAddress = server.text.toString()
            usernameValue = username.text.toString().trim()
            passwordValue = ""
            localDiagnostics = true
            render()
        }
    }

    private fun livePage(page: LinearLayout) {
        page.description(api.user?.text("workspace_name").orEmpty().ifEmpty { "直播工作区" })
        page.heading("直播")
        status(page)

        val live = session
        val active = live != null && live.text("status") !in terminalStates
        val card = page.card()
        card.heading("直播间", 18)
        if (active) {
            card.description(live.text("room_label").ifEmpty { live.text("room_id") })
            card.description(if (live.text("mode") == "attended") "值守播报" else "影子观察")
        } else if (rooms.isEmpty()) {
            card.description("工作区还没有可用的授权房间。管理员完成授权后，刷新共享配置。")
        } else {
            val roomChoice = card.selector(rooms.map { it.text("label") }, rooms.indexOfFirst { it.text("id") == selectedRoom })
            val modeChoice = card.selector(listOf("影子观察", "值守播报"), if (selectedMode == "attended") 1 else 0)
            card.action("准备并启动助播") {
                val room = rooms.getOrNull(roomChoice.selectedItemPosition) ?: return@action
                val mode = if (modeChoice.selectedItemPosition == 1) "attended" else "shadow"
                selectedRoom = room.text("id")
                selectedMode = mode
                if (mode == "attended" && !PlaybackStatus.connected) {
                    failure = "请在设备页连接设备通道并确认 USB 路由。"
                    render()
                    return@action
                }
                if (mode == "attended" && !verifiedUsb()) {
                    failure = "请在设备页完成 USB 麦克风回送测试。"
                    render()
                    return@action
                }
                confirm("确认本场直播", "请确认抖音已在所选房间开播。此操作启动助播。") {
                    createAndStart(room.text("id"), mode)
                }
            }
            card.action("设为下次默认房间", false) {
                val chosen = rooms.getOrNull(roomChoice.selectedItemPosition) ?: return@action
                val id = chosen.text("id")
                selectedRoom = id
                updateSettings("default_room_id", id)
            }
        }

        page.card().apply {
            heading("场次与送音", 18)
            sessionStatus = description("")
            deviceStatus = description("")
            if (active) {
                when (live.text("status")) {
                    "ready" -> action("启动本场助播") { startOrResume(live, "start") }
                    "paused" -> action("恢复助播") {
                        startOrResume(live, "resume")
                    }
                    "active", "starting" -> action("暂停助播") { issue("pause", localStop = true) }
                }
                action("人工接管", false) { issue("takeover", localStop = true) }
                action("结束助播", false) {
                    confirm("结束本场助播", "系统停止送音。直播仍由抖音端控制。") {
                        issue("stop", localStop = true)
                    }
                }
            }
            action("本机急停", false, alwaysEnabled = true) {
                trialAllowed = false
                PlaybackService.disarm(this@MainActivity)
                usb.stop()
                notice = "已停止本机送音"
                render()
            }
        }
        page.card().apply {
            heading("最近弹幕", 18)
            if (live != null) action("刷新弹幕", false) { refreshComments(manual = true) }
            commentPanel = linear().also { addView(it) }
            renderComments()
        }
        page.action("添加获准直播间", false) { addRoom() }
        page.action("刷新共享配置", false) { reload() }
    }

    private fun repliesPage(page: LinearLayout) {
        page.description("话术与声音")
        page.heading("常用回复")
        status(page)
        val faqCard = page.card()
        faqCard.heading("共享问答", 18)
        val candidates = listOf("新建问答") + faqs.map { it.text("question") }
        val found = faqs.indexOfFirst { it.text("id") == editingFaq }
        val choice = faqCard.selector(candidates, if (found == -1) 0 else found + 1)
        faqCard.action("打开所选问答", false) {
            val id = faqs.getOrNull(choice.selectedItemPosition - 1)?.text("id").orEmpty()
            if (id.isEmpty()) {
                editingFaq = ""
                draft = null
                draftKey = null
                render()
            } else submit({ api.call("GET", "faq/$id") }) { item ->
                editingFaq = id
                draft = FaqDraft(item.data.text("question"), item.data.text("answer"), item.etag)
                draftKey = null
                render()
            }
        }
        val activeFaq = faqs.firstOrNull { it.text("id") == editingFaq }
        if (activeFaq != null && !activeFaq.isNull("published_revision")) {
            faqCard.description("已发布版本 ${activeFaq.optInt("published_revision")}")
        }
        val question = faqCard.field("问题", draft?.question.orEmpty(), "观众常问的问题")
        val answer = faqCard.field("回复", draft?.answer.orEmpty(), "已确认可播报的答复", lines = 4)
        val previous = draft
        if (previous?.needsRefresh == true) {
            faqCard.action("读取最新版本并保留我的填写", false) {
                draft = previous.copy(question = question.text.toString(), answer = answer.text.toString())
                submit({ api.call("GET", "faq/$editingFaq") }) { newest ->
                    draft = draft?.copy(etag = newest.etag, needsRefresh = false)
                    notice = "已换用最新版本。请核对你的内容后再发布。"
                    render()
                }
            }
        }
        faqCard.action("预览话术", false) {
            val message = answer.text.toString().trim()
            AlertDialog.Builder(this).setTitle("话术预览")
                .setMessage(message.ifEmpty { "请先输入回复内容。" })
                .setPositiveButton("关闭", null).show()
        }
        faqCard.action("保存并发布") {
            val entered = FaqDraft(question.text.toString().trim(), answer.text.toString().trim(),
                previous?.etag, previous?.needsRefresh ?: false)
            draft = entered
            if (entered.question.isEmpty() || entered.answer.isEmpty()) {
                failure = "请输入问题和回复内容"
                render()
            } else if (entered.needsRefresh) {
                failure = "请先读取最新版本，再确认发布。"
                render()
            } else if (editingFaq.isEmpty() && selectedRoom.isEmpty() && rooms.isEmpty()) {
                failure = "需要先有一个授权直播间"
                render()
            } else {
                saveFaq(entered)
            }
        }

        page.card().apply {
            heading("当前音色", 18)
            val selected = config?.data?.text("voice_profile_id")
            if (voices.isEmpty()) description("没有可用的音色")
            else {
                val picker = selector(voices.map { it.text("label").ifEmpty { it.text("name") } },
                    voices.indexOfFirst { it.text("id") == selected })
                action("保存音色") {
                    val id = voices.getOrNull(picker.selectedItemPosition)?.text("id") ?: return@action
                    updateSettings("voice_profile_id", id)
                }
            }
            description("新的回复任务使用已保存的音色。")
        }
        page.action("刷新已发布内容", false) { reload() }
    }

    private fun devicePage(page: LinearLayout) {
        page.description("现场联调")
        page.heading("USB 设备")
        status(page)
        page.card().apply {
            heading("设备连接", 18)
            routeStatus = description("")
            deviceStatus = description("")
            description("检查 USB 扬声器和麦克风。首次接入请试播，并用另一台设备确认直播收音。")
            if (loggedIn) action("登记设备并连接") {
                if (Build.VERSION.SDK_INT >= 33 && checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS)
                    != PackageManager.PERMISSION_GRANTED) {
                    requestPermissions(arrayOf(Manifest.permission.POST_NOTIFICATIONS), NOTIFICATION_PERMISSION)
                } else connectDevice()
            }
            action("用 USB 试播测试音", false) {
                if (PlaybackStatus.running) {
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
            action("验证 USB 麦克风回送", false) {
                if (PlaybackStatus.running) {
                    failure = "请先关闭设备通道，并让抖音释放麦克风后再验证。"
                    render()
                } else if (checkSelfPermission(Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED) {
                    requestPermissions(arrayOf(Manifest.permission.RECORD_AUDIO), RECORD_PERMISSION)
                } else verifyUsbLoopback()
            }
            action(if (loggedIn) "停止测试并关闭设备通道" else "停止测试", false, alwaysEnabled = true) {
                trialAllowed = false
                usb.stop()
                PlaybackService.stop(this@MainActivity)
                notice = "已请求停止本机送音"
                render()
            }
        }
    }

    private fun accountPage(page: LinearLayout) {
        page.description("工作区与登录")
        page.heading("我的")
        status(page)
        page.card().apply {
            heading(api.user?.text("workspace_name").orEmpty().ifEmpty { "我的工作区" }, 18)
            description("账号  " + api.user?.text("username").orEmpty())
            val until = api.user?.text("valid_until").orEmpty()
            if (until.isNotEmpty()) description("资格截止  $until")
            description("服务地址  ${api.origin}")
            description("共享配置版本  ${config?.data?.text("revision").orEmpty().ifEmpty { "待同步" }}")
            action("同步配置", false) { reload() }
            action("退出当前设备") {
                confirm("退出登录", "退出前停止本机送音。") {
                    PlaybackService.stop(this@MainActivity)
                    usb.stop()
                    submit({ runCatching(api::logout) }) {
                        signOut()
                        render()
                    }
                }
            }
        }
    }

    private fun openLive() {
        selectedRoom = config?.data?.text("default_room_id").orEmpty().ifEmpty { rooms.firstOrNull()?.text("id").orEmpty() }
        val existing = api.lastSessionId
        render()
        if (deviceId.isEmpty() || (session == null && existing.isNotEmpty())) submit({
            val id = deviceId.ifEmpty(api::registerInstallation)
            val current = if (existing.isNotEmpty()) {
                try {
                    api.call("GET", "app/sessions/$existing").data
                } catch (error: ApiError) {
                    if (error.status == 404) JSONObject() else throw error
                }
            } else JSONObject()
            id to if (current.text("id").isEmpty()) {
                api.call("GET", "app/sessions/current?device_id=$id").data
            } else {
                current
            }
        }) { (id, current) ->
            deviceId = id
            if (current.text("id").isEmpty()) api.lastSessionId = "" else acceptSession(current)
            render()
        }
    }

    private fun reload() = submit({ loadConfig() }) {
        if (selectedRoom.isEmpty() || rooms.none { it.text("id") == selectedRoom }) openLive()
        else render()
    }

    private fun loadConfig() {
        val loadedConfig = api.call("GET", "settings")
        val loadedRooms = collection("rooms").filter { it.optBoolean("authorized") }
        val loadedVoices = collection("voice-profiles")
        val loadedFaqs = collection("faq")
        config = loadedConfig
        rooms = loadedRooms
        voices = loadedVoices
        faqs = loadedFaqs
    }

    private fun collection(path: String): List<JSONObject> {
        val items = mutableListOf<JSONObject>()
        var cursor = ""
        do {
            val requestPath = if (cursor.isEmpty()) path else
                "$path?cursor=${URLEncoder.encode(cursor, "UTF-8")}"
            val data = api.call("GET", requestPath).data
            val list = data.optJSONArray("items") ?: throw IOException("服务端列表响应格式有误")
            items += (0 until list.length()).mapNotNull(list::optJSONObject)
            val next = data.text("next_cursor")
            if (next.isNotEmpty() && next == cursor) throw IOException("服务端分页游标没有更新")
            cursor = next
        } while (cursor.isNotEmpty())
        return items
    }

    private fun updateSettings(key: String, value: String) {
        val etag = config?.etag
        if (etag == null) {
            failure = "当前未读取共享配置版本，请先刷新。"
            render()
            return
        }
        submit({
            try {
                api.call("PATCH", "settings", json(key to value), etag = etag)
            } catch (error: ApiError) {
                if (error.status == 412) config = api.call("GET", "settings")
                throw error
            }
        }) {
            config = it
            notice = "共享配置已保存"
            render()
        }
    }

    private fun saveFaq(input: FaqDraft) {
        val id = editingFaq
        val room = selectedRoom.ifEmpty { rooms.firstOrNull()?.text("id").orEmpty() }
        val key = draftKey ?: UUID.randomUUID().toString().also { draftKey = it }
        submit({
            val body = json("question" to input.question, "answer" to input.answer)
            val result = if (id.isEmpty()) {
                body.put("room_id", room)
                api.call("POST", "faq", body, idempotencyKey = key)
            } else {
                api.call("PATCH", "faq/$id", body,
                    etag = input.etag ?: throw IOException("请先打开问答以读取版本"))
            }
            val savedId = result.data.text("id").ifEmpty { id }
            if (savedId.isEmpty()) throw IOException("服务器未返回问答编号")
            val current = result.etag?.let { result } ?: api.call("GET", "faq/$savedId")
            editingFaq = savedId
            draft = input.copy(etag = current.etag)
            draftKey = null
            api.call("POST", "faq/$savedId/publish", json(), etag = current.etag
                ?: throw IOException("服务器未返回问答版本"), idempotencyKey = key)
            faqs = collection("faq")
        }) {
            notice = "问答已发布并同步"
            render()
        }
    }

    private fun connectDevice() {
        val connectionVersion = PlaybackStatus.stopVersion.get()
        submit({ api.registerInstallation() }) {
            deviceId = it
            if (connectionVersion == PlaybackStatus.stopVersion.get()) PlaybackService.start(this, deviceId)
            render()
            if (session == null) submit({
                api.call("GET", "app/sessions/current?device_id=$deviceId").data
            }) { current ->
                acceptSession(current)
                render()
            }
        }
    }

    private fun addRoom() {
        val form = linear().apply { setPadding(dp(24), dp(6), dp(24), dp(12)) }
        val key = form.field("直播间标识", "", "填写获准房间的标识")
        val alias = form.field("名称", "", "如 门店直播间")
        val authorization = form.field("授权引用", "", "如 平台工单编号")
        val dialog = AlertDialog.Builder(this).setTitle("添加获准直播间").setView(form)
            .setNegativeButton("返回", null).setPositiveButton("保存", null).create()
        dialog.setOnShowListener {
            dialog.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener {
                val roomKey = key.text.toString().trim()
                val label = alias.text.toString().trim()
                if (roomKey.isEmpty() || label.isEmpty()) {
                    if (roomKey.isEmpty()) key.error = "请输入直播间标识"
                    if (label.isEmpty()) alias.error = "请输入直播间名称"
                    return@setOnClickListener
                }
                val reference = authorization.text.toString().trim()
                dialog.dismiss()
                submit({
                    api.call("POST", "rooms", json("room_key" to roomKey, "label" to label).apply {
                        if (reference.isNotEmpty()) put("authorization_ref", reference)
                    }, idempotencyKey = UUID.randomUUID().toString())
                }) {
                    reload()
                }
            }
        }
        dialog.show()
    }

    private fun verifyUsbLoopback() {
        trialAllowed = true
        submit({ usb.verifyLoopback { trialAllowed } }) {
            notice = "已用同一部手机验证 USB 播放和麦克风回送。直播观众端仍需独立收听确认。"
            render()
        }
    }

    private fun startOrResume(live: JSONObject, action: String) {
        if (live.text("mode") == "attended" && (!PlaybackStatus.connected || !verifiedUsb())) {
            failure = "请在设备页验证 USB 回送并连接设备通道。"
            render()
        } else issue(action, armAfter = true)
    }

    private fun createAndStart(room: String, mode: String) {
        val startedAtEpoch = PlaybackStatus.stopVersion.get()
        val signature = "$room:$mode"
        val key = createSessionKey?.takeIf { it.signature == signature }?.value
            ?: UUID.randomUUID().toString().also { createSessionKey = ActionKey(signature, it) }
        submit({
            val id = deviceId.ifEmpty(api::registerInstallation)
            val created = api.call("POST", "app/sessions",
                json("room_id" to room, "mode" to mode, "device_id" to id),
                idempotencyKey = key).data
            id to created
        }) { (id, created) ->
            deviceId = id
            createSessionKey = null
            acceptSession(created)
            if (startedAtEpoch == PlaybackStatus.stopVersion.get()) issue("start", armAfter = mode == "attended")
            else render()
        }
    }

    private fun issue(action: String, localStop: Boolean = false, armAfter: Boolean = false) {
        val current = session ?: return
        val startedAtEpoch = PlaybackStatus.stopVersion.get()
        if (localStop) {
            PlaybackService.disarm(this)
            usb.stop()
        }
        val signature = "${current.text("id")}:${current.optLong("generation")}:$action"
        val key = currentActionKey?.takeIf { it.signature == signature }?.value
            ?: UUID.randomUUID().toString().also { currentActionKey = ActionKey(signature, it) }
        submit({
            try {
                api.call("POST", "app/sessions/${current.text("id")}/controls",
                    json("action" to action, "expected_generation" to current.optLong("generation")),
                    idempotencyKey = key).data
            } catch (error: ApiError) {
                if (error.status != 409) throw error
                val latest = api.call("GET", "app/sessions/${current.text("id")}").data
                throw SessionConflict(latest, error.message.orEmpty())
            }
        }) { result ->
            currentActionKey = null
            acceptSession(result)
            if (armAfter && startedAtEpoch == PlaybackStatus.stopVersion.get() && result.text("mode") == "attended" &&
                result.text("status") in listOf("active", "starting") && verifiedUsb()) {
                deviceId = result.text("device_id").ifEmpty { deviceId }
                if (deviceId.isNotEmpty()) PlaybackService.start(this, deviceId, armVersion = startedAtEpoch)
            }
            render()
        }
    }

    private fun acceptSession(value: JSONObject) {
        val id = value.text("id")
        if (id.isEmpty()) return
        val changedSession = session?.text("id") != id
        if (changedSession) clearComments()
        session = value
        api.lastSessionId = if (value.text("status") in terminalStates) "" else id
        if (value.text("status") in terminalStates && PlaybackStatus.armed) PlaybackService.stop(this)
        if (changedSession) refreshComments()
    }

    private fun refreshComments(manual: Boolean = false) {
        val id = session?.text("id").orEmpty()
        if (!loggedIn || currentPage != "直播" || id.isEmpty() || isDestroyed) return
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
                val data = api.call("GET", "app/sessions/$id/comments?limit=10").data
                val items = data.optJSONArray("items") ?: throw IOException("弹幕列表响应格式有误")
                (0 until items.length()).mapNotNull(items::optJSONObject).map { item ->
                    RecentComment(item.text("id"), item.text("text"), item.text("received_at"),
                        item.text("decision"))
                }
            }
            main.post {
                if (isDestroyed || request != commentRequest) return@post
                val previous = recentComments
                val previouslyFailed = commentsFailed
                commentsLoading = false
                val wasLoading = showCommentLoading
                showCommentLoading = false
                result.onSuccess { items ->
                    recentComments = items
                    commentsFailed = false
                }.onFailure { error ->
                    if (error is ApiError && error.status in listOf(401, 403, 404)) recentComments = null
                    commentsFailed = true
                }
                if (wasLoading || previouslyFailed != commentsFailed || previous != recentComments) renderComments()
            }
        }
    }

    private fun renderComments() {
        val panel = commentPanel ?: return
        panel.removeAllViews()
        val comments = recentComments.orEmpty()
        when {
            session == null -> panel.description("场次创建后显示弹幕")
            showCommentLoading -> panel.description("正在读取弹幕…")
            commentsFailed -> panel.description(if (comments.isEmpty()) "暂时无法读取弹幕，请重试"
                else "刷新失败，显示上次读取的弹幕").setTextColor(ERROR)
            comments.isEmpty() -> panel.description("本场暂无弹幕")
        }
        comments.forEach { comment ->
            val time = runCatching {
                "接收 " + COMMENT_TIME.format(Instant.parse(comment.receivedAt).atZone(ZoneId.systemDefault()))
            }.getOrNull()
            val decision = when (comment.decision) {
                "handoff" -> "待人工处理"
                "shadow" -> "影子观察"
                "queued" -> "已排队"
                "queue_full" -> "播报队列已满"
                "voice_unavailable" -> "暂时无法生成语音"
                else -> ""
            }
            val details = listOfNotNull(time, decision.ifEmpty { null }).joinToString(" · ")
            if (details.isNotEmpty()) panel.description(details).textSize = 12f
            panel.description(comment.text).apply {
                setTextColor(INK)
                maxLines = 3
                ellipsize = TextUtils.TruncateAt.END
            }
        }
    }

    private fun clearComments() {
        commentRequest++
        recentComments = null
        commentsLoading = false
        showCommentLoading = false
        commentsFailed = false
    }

    private fun updateStatus() {
        deviceStatus?.text = PlaybackStatus.description
        val route = usb.route()
        routeStatus?.text = "USB 输出  ${route.label.ifEmpty { "未检测到" }}\nUSB 麦克风  " +
            (route.input?.productName?.toString() ?: "未检测到") +
            "\n回送测试  " + if (VerifiedRoute.matches(route)) "已通过" else "待验证"
        val active = session
        sessionStatus?.text = when (active?.text("status")) {
            "ready" -> "已准备"
            "starting" -> "正在核验开播与设备"
            "active" -> "正在助播"
            "paused" -> "已暂停"
            "stopping" -> "正在结束"
            "ended" -> "已结束"
            "failed" -> "场次启动失败"
            "interrupted" -> "场次中断"
            else -> "尚未创建场次"
        }
    }

    private fun verifiedUsb(): Boolean = VerifiedRoute.matches(usb.route())

    private fun status(page: LinearLayout) {
        if (failure.isNotEmpty()) page.description(failure).setTextColor(ERROR)
        if (notice.isNotEmpty()) page.description(notice).setTextColor(ACCENT)
        if (busy) page.description("正在处理…")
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
        busy = true
        failure = ""
        notice = ""
        render()
    }

    private fun handleError(error: Throwable) {
        if (error is SessionConflict) {
            acceptSession(error.latest)
            currentActionKey = null
        }
        if (error is ApiError && error.status in listOf(401, 403) && (!api.hasCredentials || error.status == 401)) {
            PlaybackService.stop(this)
            api.clear()
            signOut()
        }
        if (error is ApiError && error.status == 412) {
            draft = draft?.copy(needsRefresh = editingFaq.isNotEmpty() && currentPage == "回复")
            failure = "共享内容已从其他端更新。请读取最新版本后确认。"
        } else {
            failure = error.message ?: "操作失败，请重试"
        }
    }

    private fun signOut() {
        loggedIn = false
        passwordValue = ""
        deviceId = ""
        session = null
        clearComments()
        config = null
        rooms = emptyList()
        faqs = emptyList()
        voices = emptyList()
        draft = null
        editingFaq = ""
        currentActionKey = null
        draftKey = null
        createSessionKey = null
        selectedRoom = ""
        selectedMode = "shadow"
    }

    private fun confirm(title: String, message: String, action: () -> Unit) {
        AlertDialog.Builder(this).setTitle(title).setMessage(message)
            .setNegativeButton("返回", null).setPositiveButton("确认") { _, _ -> action() }.show()
    }

    override fun onRequestPermissionsResult(requestCode: Int, permissions: Array<out String>, results: IntArray) {
        super.onRequestPermissionsResult(requestCode, permissions, results)
        if (requestCode == NOTIFICATION_PERMISSION) connectDevice()
        if (requestCode == RECORD_PERMISSION) {
            if (results.firstOrNull() == PackageManager.PERMISSION_GRANTED) verifyUsbLoopback()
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
            background = rounded(Color.WHITE, 18, LINE)
            setPadding(dp(14), dp(12), dp(14), dp(12))
            this@card.addView(this, LinearLayout.LayoutParams(-1, -2).apply { topMargin = dp(12) })
        }

    private fun LinearLayout.field(label: String, value: String, placeholder: String,
                                   kind: Int = InputType.TYPE_CLASS_TEXT, lines: Int = 1): EditText {
        heading(label, 14)
        return EditText(context).apply {
            background = rounded(Color.WHITE, 12, LINE)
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
            this@field.addView(this, LinearLayout.LayoutParams(-1, -2))
        }
    }

    private fun LinearLayout.selector(values: List<String>, selected: Int): Spinner =
        Spinner(context).apply {
            background = rounded(Color.WHITE, 12, LINE)
            setPadding(dp(8), 0, dp(5), 0)
            adapter = ArrayAdapter(context, android.R.layout.simple_spinner_dropdown_item, values)
            setSelection(selected.coerceAtLeast(0))
            this@selector.addView(this, LinearLayout.LayoutParams(-1, dp(48)).apply { topMargin = dp(7) })
        }

    private fun LinearLayout.action(label: String, primary: Boolean = true,
                                    alwaysEnabled: Boolean = false, invoke: () -> Unit) {
        addView(button(label, primary, invoke).apply { if (alwaysEnabled) isEnabled = true },
            LinearLayout.LayoutParams(-1, dp(48)).apply { topMargin = dp(9) })
    }

    private fun button(label: String, primary: Boolean, invoke: () -> Unit) = Button(this).apply {
        text = label
        isAllCaps = false
        textSize = 14f
        typeface = Typeface.DEFAULT_BOLD
        isEnabled = !busy
        setTextColor(if (primary) Color.WHITE else ACCENT)
        background = rounded(if (primary) INK else MINT, 24)
        backgroundTintList = ColorStateList.valueOf(if (primary) INK else MINT)
        setOnClickListener { invoke() }
    }

    private data class FaqDraft(val question: String, val answer: String, val etag: String?, val needsRefresh: Boolean = false)
    private data class RecentComment(val id: String, val text: String, val receivedAt: String, val decision: String)
    private data class ActionKey(val signature: String, val value: String)
    private class SessionConflict(val latest: JSONObject, message: String) : IOException(message)

    companion object {
        private const val NOTIFICATION_PERMISSION = 41
        private const val RECORD_PERMISSION = 42
        private val COMMENT_TIME = DateTimeFormatter.ofPattern("HH:mm:ss")
        private val terminalStates = setOf("ended", "interrupted", "failed")
        private val INK = Color.rgb(21, 52, 43)
        private val ACCENT = Color.rgb(32, 101, 73)
        private val MUTED = Color.rgb(78, 100, 92)
        private val BACKGROUND = Color.rgb(243, 247, 242)
        private val MINT = Color.rgb(217, 240, 225)
        private val LINE = Color.rgb(203, 222, 211)
        private val ERROR = Color.rgb(156, 56, 45)
    }
}
