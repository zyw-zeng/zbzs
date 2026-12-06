package cn.zbzs.liveassistant

import android.app.Activity
import android.content.Intent
import android.os.Build
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.Checkbox
import androidx.compose.material3.FilterChip
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.NavigationBar
import androidx.compose.material3.NavigationBarItem
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.drawscope.Fill
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import org.json.JSONArray
import org.json.JSONObject
import java.io.IOException
import java.net.URLEncoder
import java.util.UUID
import java.util.concurrent.ExecutorService
import java.util.concurrent.Executors

/** Compose 评审入口：与 MainActivity 共用真实登录、场次和商品接口。 */
class ComposePrototypeActivity : ComponentActivity() {
    private lateinit var controller: PrototypeController
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        controller = PrototypeController(this)
        setContent { LiveAssistantPrototypeApp(controller) }
        controller.restoreIfAvailable()
    }
    override fun onDestroy() { controller.close(); super.onDestroy() }
}

private data class PrototypeState(
    val loggedIn: Boolean = false,
    val accountLabel: String = "",
    val rooms: List<JSONObject> = emptyList(),
    val products: List<JSONObject> = emptyList(),
    val comments: List<JSONObject> = emptyList(),
    val session: JSONObject? = null,
    val deviceId: String = "",
    val selectedRoomId: String = "",
    val loading: Boolean = false,
    val message: String = "",
    val error: String = "",
)

private class PrototypeController(private val activity: Activity) {
    private val jobs: ExecutorService = Executors.newSingleThreadExecutor()
    private val api: LiveApi
    private var pendingProductKey: String? = null
    private var pendingSessionKey: Pair<String, String>? = null
    val state = mutableStateOf(PrototypeState())

    init { AppState.initialize(activity); api = AppState.api }

    fun restoreIfAvailable() {
        if (!api.hasCredentials) return
        submit {
            val account = api.restore()
            val scope = api.loginScope ?: throw IOException("登录会话已失效")
            val device = api.registerInstallation(scope)
            snapshot(scope, device, account, "已恢复登录并读取工作区")
        }
    }

    fun login(username: String, password: String, debugOrigin: String, rememberDevice: Boolean) = submit {
        val account = api.login(username.trim(), password, debugOrigin.trim().ifEmpty { null }, rememberDevice)
        val scope = api.loginScope ?: throw IOException("服务器未返回登录会话")
        val device = api.registerInstallation(scope)
        snapshot(scope, device, account, "登录成功")
    }

    fun refresh() {
        val scope = api.loginScope ?: return
        submit { snapshot(scope, state.value.deviceId, api.user, "已刷新工作区数据") }
    }

    fun selectRoom(roomId: String) {
        if (roomId.isBlank() || roomId == state.value.selectedRoomId) return
        state.value = state.value.copy(selectedRoomId = roomId)
        refresh()
    }

    fun toggleSession() {
        val scope = api.loginScope ?: return
        val current = state.value.session
        val roomId = state.value.selectedRoomId.ifEmpty { state.value.rooms.firstOrNull()?.text("id").orEmpty() }
        if (roomId.isEmpty() && current == null) return fail("请先选择已授权直播间")
        submit {
            if (current == null || current.text("status") in listOf("ended", "stopping", "failed", "interrupted")) {
                val readiness = api.call("GET", "app/rooms/${encode(roomId)}/start-readiness?mode=attended&device_id=${encode(state.value.deviceId)}&narration_enabled=false", expectedScope = scope).data
                val signature = "$roomId\n${state.value.deviceId}\nattended\nfalse"
                val createKey = pendingSessionKey?.takeIf { it.first == signature }?.second
                    ?: UUID.randomUUID().toString().also { pendingSessionKey = signature to it }
                val created = api.call("POST", "app/sessions",
                    json("room_id" to roomId, "device_id" to state.value.deviceId, "mode" to "attended", "narration_enabled" to false),
                    idempotencyKey = createKey, expectedScope = scope).data
                val latest = if (created.text("status") == "ready") api.call(
                    "POST", "app/sessions/${encode(created.text("id"))}/controls",
                    json("action" to "start", "expected_generation" to created.optLong("generation", -1L)),
                    idempotencyKey = UUID.randomUUID().toString(), expectedScope = scope).data else created
                pendingSessionKey = null
                snapshot(scope, state.value.deviceId, api.user, readiness.text("status").ifEmpty { "已完成开播检查" } + "，已提交助播启动").copy(session = latest)
            } else {
                val action = when (current.text("status")) {
                    "active", "starting" -> "pause"
                    "ready" -> "start"
                    else -> "resume"
                }
                val latest = api.call("POST", "app/sessions/${encode(current.text("id"))}/controls",
                    json("action" to action, "expected_generation" to current.optLong("generation", -1L)),
                    idempotencyKey = UUID.randomUUID().toString(), expectedScope = scope).data
                snapshot(scope, state.value.deviceId, api.user, if (action == "pause") "已提交暂停" else "已提交恢复").copy(session = latest)
            }
        }
    }

    fun stopSession() {
        val scope = api.loginScope ?: return
        val current = state.value.session ?: return
        submit {
            val latest = api.call("POST", "app/sessions/${encode(current.text("id"))}/controls",
                json("action" to "stop", "expected_generation" to current.optLong("generation", -1L)),
                idempotencyKey = UUID.randomUUID().toString(), expectedScope = scope).data
            snapshot(scope, state.value.deviceId, api.user, "已提交结束，等待设备停声确认").copy(session = latest)
        }
    }

    fun emergencyStop() {
        PlaybackService.stop()
        state.value = state.value.copy(message = "已停止本机送音", error = "")
    }

    fun publishProduct(product: String, fact: String, count: Int = 15) {
        val scope = api.loginScope ?: return
        val roomId = state.value.selectedRoomId.ifEmpty { state.value.rooms.firstOrNull()?.text("id").orEmpty() }
        if (roomId.isEmpty()) return fail("请先选择商品所属直播间")
        if (product.trim().isEmpty() || fact.trim().isEmpty()) return fail("请填写商品名和商品事实 / 卖点")
        submit {
            val signature = "${roomId.trim()}\n${product.trim()}\n${fact.trim()}"
            val productKey = pendingProductKey?.takeIf { it.startsWith(signature + "\n") }
                ?: "${signature}\n${UUID.randomUUID()}".also { pendingProductKey = it }
            val created = api.call("POST", "products", json("room_id" to roomId, "product" to product.trim(), "fact" to fact.trim()),
                idempotencyKey = productKey.substringAfterLast('\n'), expectedScope = scope)
            val id = created.data.text("id")
            if (id.isEmpty()) throw IOException("服务器未返回商品编号")
            api.call("POST", "products/${encode(id)}/enrich", json(),
                idempotencyKey = UUID.randomUUID().toString(), expectedScope = scope)
            val confirmedKnowledge = api.call("POST", "products/${encode(id)}/knowledge", json(),
                idempotencyKey = UUID.randomUUID().toString(), expectedScope = scope)
            val narration = api.call("POST", "products/${encode(id)}/narration/generate", json("count" to count),
                idempotencyKey = UUID.randomUUID().toString(), expectedScope = scope)
            val narrationItems = narration.data.optJSONArray("items") ?: throw IOException("服务器未返回生成的话术")
            val lineIds = (0 until narrationItems.length()).mapNotNull { narrationItems.optJSONObject(it)?.text("id")?.takeIf(String::isNotEmpty) }
            if (lineIds.isEmpty()) throw IOException("服务器未生成有效话术")
            api.call("POST", "products/${encode(id)}/narration/confirm",
                json("line_ids" to JSONArray(lineIds)), idempotencyKey = UUID.randomUUID().toString(), expectedScope = scope)
            val audio = api.call("POST", "products/${encode(id)}/audio", json(),
                idempotencyKey = UUID.randomUUID().toString(), expectedScope = scope)
            val generated = audio.data.optInt("generated", -1)
            val total = audio.data.optInt("total", -1)
            if (generated < 0 || total < 0 || generated < total) {
                throw IOException("讲解音频尚未全部生成，请稍后重试")
            }
            val published = api.call("POST", "products/${encode(id)}/publish", json(), etag = confirmedKnowledge.etag,
                idempotencyKey = UUID.randomUUID().toString(), expectedScope = scope)
            snapshot(scope, state.value.deviceId, api.user, "商品已发布，知识库、$count 条话术和音频已准备").copy(
                products = listOf(published.data) + state.value.products.filter { it.text("id") != id })
                .also { pendingProductKey = null }
        }
    }

    fun logout() {
        PlaybackService.stop()
        submit {
            api.logout()
            pendingProductKey = null
            pendingSessionKey = null
            PrototypeState(message = "已退出当前账号")
        }
    }

    fun openFullActivity() { activity.startActivity(Intent(activity, MainActivity::class.java)) }
    fun close() = jobs.shutdownNow()

    private fun submit(operation: () -> PrototypeState) = submit(operation) { result -> state.value = result }
    private fun submit(operation: () -> PrototypeState, onSuccess: (PrototypeState) -> Unit) {
        state.value = state.value.copy(loading = true, error = "")
        jobs.execute {
            val result = runCatching(operation)
            activity.runOnUiThread {
                if (result.isSuccess) onSuccess(result.getOrThrow().copy(loading = false))
                else state.value = state.value.copy(loading = false, error = result.exceptionOrNull()?.message ?: "请求失败")
            }
        }
    }
    private fun fail(message: String) { state.value = state.value.copy(error = message, message = "") }

    private fun snapshot(scope: LoginScope, device: String, account: JSONObject?, message: String): PrototypeState {
        val rooms = items(api.call("GET", "rooms?limit=100", expectedScope = scope).data)
        val selected = state.value.selectedRoomId.takeIf { id -> rooms.any { it.text("id") == id } } ?: rooms.firstOrNull()?.text("id").orEmpty()
        val productsPath = if (selected.isEmpty()) "products?limit=100" else "products?room_id=${encode(selected)}&limit=100"
        val products = items(api.call("GET", productsPath, expectedScope = scope).data)
        val current = api.call("GET", "app/sessions/current?device_id=${encode(device)}", expectedScope = scope).data.takeIf { it.length() > 0 }
        val comments = current?.text("id")?.takeIf(String::isNotEmpty)?.let { id -> items(api.call("GET", "app/sessions/${encode(id)}/comments", expectedScope = scope).data) }.orEmpty()
        return PrototypeState(true, account?.text("workspace_name").orEmpty().ifEmpty { "商户工作区" }, rooms, products, comments, current, device, selected, message = message)
    }
    private fun items(data: JSONObject): List<JSONObject> {
        val array = data.optJSONArray("items") ?: JSONArray()
        return (0 until array.length()).mapNotNull(array::optJSONObject)
    }
    private fun encode(value: String) = URLEncoder.encode(value, "UTF-8")
}

private val PrototypeInk = Color(0xFF0F172A)
private val PrototypeMuted = Color(0xFF64748B)
private val PrototypeCanvas = Color(0xFFF1F5FF)
private val PrototypePrimary = Color(0xFF4F46E5)
private val PrototypePrimaryEnd = Color(0xFF2563EB)
private val PrototypePositive = Color(0xFF0F766E)
private val PrototypeWarning = Color(0xFFB45309)
private val PrototypeDanger = Color(0xFFB42318)

@Composable
private fun LiveAssistantPrototypeApp(controller: PrototypeController) {
    val snapshot = controller.state.value
    AmbientBackground { if (!snapshot.loggedIn) PrototypeLogin(controller, snapshot) else PrototypeShell(controller, snapshot) }
}

@Composable
private fun AmbientBackground(content: @Composable () -> Unit) {
    Box(Modifier.fillMaxSize()) {
        Canvas(Modifier.fillMaxSize()) {
            drawRect(PrototypeCanvas, style = Fill)
            drawCircle(Color(0xFF6366F1).copy(alpha = .16f), size.maxDimension * .48f, androidx.compose.ui.geometry.Offset(size.width * .06f, size.height * .04f))
            drawCircle(Color(0xFF0EA5E9).copy(alpha = .13f), size.maxDimension * .42f, androidx.compose.ui.geometry.Offset(size.width * .96f, size.height * .64f))
        }
        content()
    }
}

@Composable
private fun PrototypeLogin(controller: PrototypeController, snapshot: PrototypeState) {
    var username by rememberSaveable { mutableStateOf("") }
    var password by rememberSaveable { mutableStateOf("") }
    var origin by rememberSaveable { mutableStateOf("") }
    var rememberDevice by rememberSaveable { mutableStateOf(true) }
    LazyColumn(Modifier.fillMaxSize().padding(horizontal = 22.dp).navigationBarsPadding(), contentPadding = PaddingValues(top = 56.dp, bottom = 32.dp), verticalArrangement = Arrangement.spacedBy(16.dp)) {
        item { Text("直播助手", color = PrototypeInk, fontSize = 34.sp, fontWeight = FontWeight.Bold); Spacer(Modifier.height(8.dp)); Text("登录后只处理现场需要的动作。", color = PrototypeMuted, fontSize = 15.sp) }
        item {
            FrostedCard {
                Text("商户账号", color = PrototypeInk, fontWeight = FontWeight.SemiBold, fontSize = 20.sp)
                Spacer(Modifier.height(14.dp))
                OutlinedTextField(username, { username = it }, Modifier.fillMaxWidth(), singleLine = true, label = { Text("账号") }, placeholder = { Text("输入商户账号") }, shape = RoundedCornerShape(14.dp))
                Spacer(Modifier.height(10.dp))
                OutlinedTextField(password, { password = it }, Modifier.fillMaxWidth(), singleLine = true, label = { Text("密码") }, placeholder = { Text("输入登录密码") }, visualTransformation = PasswordVisualTransformation(), shape = RoundedCornerShape(14.dp))
                if (BuildConfig.DEBUG) { Spacer(Modifier.height(10.dp)); OutlinedTextField(origin, { origin = it }, Modifier.fillMaxWidth(), singleLine = true, label = { Text("调试服务地址") }, placeholder = { Text("http://10.0.2.2:8010") }, shape = RoundedCornerShape(14.dp)) }
                Row(verticalAlignment = Alignment.CenterVertically) { Checkbox(rememberDevice, { rememberDevice = it }); Text("记住本机", color = PrototypeMuted, fontSize = 13.sp) }
                GradientButton("登录并进入工作台", enabled = !snapshot.loading && username.isNotBlank() && password.isNotBlank()) { controller.login(username, password, origin, rememberDevice) }
                if (snapshot.error.isNotEmpty()) Text(snapshot.error, color = PrototypeDanger, fontSize = 13.sp)
                TextButton(onClick = controller::openFullActivity) { Text("先查看离线 USB 自检说明", color = PrototypePrimary) }
            }
        }
        item { Text("已接入真实登录、场次和商品接口；USB 通道由完整设备页负责。", color = PrototypeMuted, fontSize = 12.sp) }
    }
}

@Composable
private fun PrototypeShell(controller: PrototypeController, snapshot: PrototypeState) {
    var tab by rememberSaveable { mutableIntStateOf(0) }
    var showDevice by rememberSaveable { mutableStateOf(false) }
    val tabs = listOf("直播", "内容", "我的")
    Scaffold(containerColor = Color.Transparent, bottomBar = {
        NavigationBar(Modifier.navigationBarsPadding().padding(horizontal = 14.dp, vertical = 8.dp).clip(RoundedCornerShape(24.dp)), containerColor = Color.White.copy(alpha = .78f), tonalElevation = 0.dp) {
            tabs.forEachIndexed { index, label -> NavigationBarItem(index == tab, { tab = index }, icon = { Text(if (index == 0) "●" else "○", fontSize = 16.sp) }, label = { Text(label) }) }
        }
    }) { padding ->
        when {
            showDevice -> PrototypeDevice(Modifier.padding(padding), snapshot, controller) { showDevice = false }
            tab == 0 -> PrototypeLive(Modifier.padding(padding), snapshot, controller) { showDevice = true }
            tab == 1 -> PrototypeContent(Modifier.padding(padding), snapshot, controller)
            else -> PrototypeAccount(Modifier.padding(padding), snapshot, controller)
        }
    }
}

@Composable
private fun PrototypeLive(modifier: Modifier, snapshot: PrototypeState, controller: PrototypeController, onOpenDevice: () -> Unit) {
    val session = snapshot.session
    val status = session?.text("status").orEmpty()
    val running = status == "active" || status == "starting"
    val primary = when { running -> "暂停助播"; status == "paused" -> "恢复助播"; session != null && status !in listOf("ended", "stopping", "failed", "interrupted") -> "启动本场助播"; else -> "准备并启动助播" }
    LazyColumn(modifier.fillMaxSize().padding(horizontal = 18.dp), contentPadding = PaddingValues(top = 28.dp, bottom = 24.dp), verticalArrangement = Arrangement.spacedBy(14.dp)) {
        item { Text("直播工作台", color = PrototypeInk, fontSize = 30.sp, fontWeight = FontWeight.Bold); Text(snapshot.accountLabel, color = PrototypeMuted, fontSize = 13.sp) }
        item {
            FrostedCard {
                Text("选择直播间", color = PrototypeInk, fontWeight = FontWeight.Bold, fontSize = 18.sp); Spacer(Modifier.height(8.dp))
                if (snapshot.rooms.isEmpty()) Text("暂无已授权直播间，请先在网页端授权。", color = PrototypeWarning, fontSize = 13.sp)
                else Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) { snapshot.rooms.forEach { room -> FilterChip(snapshot.selectedRoomId == room.text("id"), { controller.selectRoom(room.text("id")) }, label = { Text(room.text("label").ifEmpty { room.text("room_key") }) }) } }
            }
        }
        item {
            FrostedCard {
                Text("预检摘要", color = PrototypeInk, fontWeight = FontWeight.Bold, fontSize = 18.sp)
                SettingLine("房间授权", if (snapshot.rooms.isEmpty()) "待配置" else "已授权")
                SettingLine("评论源", if (session == null) "待检查" else session.text("source").ifEmpty { "已连接" })
                SettingLine("场次状态", statusLabel(status))
                SettingLine("设备", if (snapshot.deviceId.isEmpty()) "待登记" else snapshot.deviceId)
                TextButton(onClick = onOpenDevice, modifier = Modifier.fillMaxWidth()) { Text("检查 USB 音频设备", color = PrototypePrimary) }
            }
        }
        item {
            FrostedCard {
                Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(10.dp)) { StatusDot(running); Column(Modifier.weight(1f)) { Text(if (running) "助播运行中" else statusLabel(status), color = PrototypeInk, fontWeight = FontWeight.Bold, fontSize = 20.sp); Text(if (running) "评论源已连接 · 场次状态实时同步" else "完成开播检查后再开始送音", color = PrototypeMuted, fontSize = 13.sp) }; Text(if (running) "LIVE" else "READY", color = if (running) PrototypePositive else PrototypePrimary, fontWeight = FontWeight.Bold, fontSize = 12.sp) }
                Spacer(Modifier.height(12.dp)); GradientButton(primary, enabled = !snapshot.loading && (snapshot.selectedRoomId.isNotEmpty() || session != null)) { controller.toggleSession() }
                if (session != null && status !in listOf("ended", "stopping")) { Spacer(Modifier.height(8.dp)); OutlineButton("结束助播", !snapshot.loading, true) { controller.stopSession() } }
                Spacer(Modifier.height(8.dp)); OutlineButton("本机急停", true, true, controller::emergencyStop)
            }
        }
        item {
            FrostedCard {
                Row(verticalAlignment = Alignment.CenterVertically) { Text("最近弹幕", color = PrototypeInk, fontWeight = FontWeight.Bold, fontSize = 18.sp, modifier = Modifier.weight(1f)); Text(if (snapshot.comments.isEmpty()) "暂无" else "${snapshot.comments.size} 条", color = PrototypePositive, fontSize = 12.sp) }
                Spacer(Modifier.height(8.dp)); snapshot.comments.takeLast(5).forEach { comment -> CommentRow(comment.text("text").ifEmpty { comment.text("content") }, comment.text("received_at")); Spacer(Modifier.height(8.dp)) }
            }
        }
        if (snapshot.message.isNotEmpty()) item { Text(snapshot.message, color = PrototypePositive, fontSize = 13.sp) }
        if (snapshot.error.isNotEmpty()) item { Text(snapshot.error, color = PrototypeDanger, fontSize = 13.sp) }
    }
}

@Composable
private fun PrototypeContent(modifier: Modifier, snapshot: PrototypeState, controller: PrototypeController) {
    var product by rememberSaveable { mutableStateOf("") }
    var fact by rememberSaveable { mutableStateOf("") }
    var countText by rememberSaveable { mutableStateOf("15") }
    val count = countText.toIntOrNull()?.takeIf { it in 1..50 } ?: 0
    LazyColumn(modifier.fillMaxSize().padding(horizontal = 18.dp), contentPadding = PaddingValues(top = 28.dp, bottom = 24.dp), verticalArrangement = Arrangement.spacedBy(14.dp)) {
        item { Text("内容", color = PrototypeInk, fontSize = 30.sp, fontWeight = FontWeight.Bold); Text("录入商品事实，自动生成知识库与讲解话术", color = PrototypeMuted, fontSize = 13.sp) }
        item {
            FrostedCard {
                Text("录入商品事实", color = PrototypeInk, fontWeight = FontWeight.Bold, fontSize = 18.sp); Spacer(Modifier.height(10.dp))
                OutlinedTextField(product, { product = it }, Modifier.fillMaxWidth(), singleLine = true, label = { Text("商品名") }); Spacer(Modifier.height(10.dp))
                OutlinedTextField(fact, { fact = it }, Modifier.fillMaxWidth(), minLines = 3, label = { Text("商品事实 / 卖点") }); Spacer(Modifier.height(12.dp))
                OutlinedTextField(countText, { countText = it }, Modifier.fillMaxWidth(), singleLine = true, label = { Text("生成话术条数（1-50）") }); Spacer(Modifier.height(12.dp))
                GradientButton("发布并生成话术", enabled = !snapshot.loading && snapshot.rooms.isNotEmpty() && count > 0) { controller.publishProduct(product, fact, count); product = ""; fact = "" }
                if (snapshot.rooms.isEmpty()) Text("暂无授权直播间，无法提交商品事实。", color = PrototypeWarning, fontSize = 12.sp)
            }
        }
        item {
            FrostedCard {
                Text("我的商品", color = PrototypeInk, fontWeight = FontWeight.Bold, fontSize = 18.sp); Spacer(Modifier.height(8.dp))
                if (snapshot.products.isEmpty()) Text("暂无商品。录入后会在这里同步发布状态。", color = PrototypeMuted, fontSize = 13.sp)
                else snapshot.products.forEach { item -> ProductRow(item); Spacer(Modifier.height(8.dp)) }
            }
        }
        if (snapshot.message.isNotEmpty()) item { Text(snapshot.message, color = PrototypePositive, fontSize = 13.sp) }
        if (snapshot.error.isNotEmpty()) item { Text(snapshot.error, color = PrototypeDanger, fontSize = 13.sp) }
    }
}

@Composable
private fun PrototypeAccount(modifier: Modifier, snapshot: PrototypeState, controller: PrototypeController) {
    LazyColumn(modifier.fillMaxSize().padding(horizontal = 18.dp), contentPadding = PaddingValues(top = 28.dp, bottom = 24.dp), verticalArrangement = Arrangement.spacedBy(14.dp)) {
        item { Text("我的", color = PrototypeInk, fontSize = 30.sp, fontWeight = FontWeight.Bold); Text("商户工作区与使用概览", color = PrototypeMuted, fontSize = 13.sp) }
        item {
            FrostedCard {
                Text(snapshot.accountLabel, color = PrototypeInk, fontWeight = FontWeight.Bold, fontSize = 20.sp)
                SettingLine("绑定设备", snapshot.deviceId.ifEmpty { "待登记" }); SettingLine("授权房间", "${snapshot.rooms.size} 个"); SettingLine("商品事实", "${snapshot.products.size} 条"); SettingLine("应用版本", BuildConfig.VERSION_NAME)
                HorizontalDivider(color = Color.White.copy(alpha = .72f)); TextButton(onClick = controller::refresh) { Text("同步配置", color = PrototypePrimary) }; TextButton(onClick = controller::logout) { Text("退出当前账号", color = PrototypeDanger) }
            }
        }
        if (snapshot.message.isNotEmpty()) item { Text(snapshot.message, color = PrototypePositive, fontSize = 13.sp) }
        if (snapshot.error.isNotEmpty()) item { Text(snapshot.error, color = PrototypeDanger, fontSize = 13.sp) }
    }
}

@Composable
private fun PrototypeDevice(modifier: Modifier, snapshot: PrototypeState, controller: PrototypeController, onBack: () -> Unit) {
    LazyColumn(modifier.fillMaxSize().padding(horizontal = 18.dp), contentPadding = PaddingValues(top = 28.dp, bottom = 24.dp), verticalArrangement = Arrangement.spacedBy(14.dp)) {
        item { TextButton(onClick = onBack) { Text("← 返回直播", color = PrototypePrimary) }; Text("设备", color = PrototypeInk, fontSize = 30.sp, fontWeight = FontWeight.Bold); Text("设备登记由接口完成，USB 回送验证使用完整设备页。", color = PrototypeMuted, fontSize = 13.sp) }
        item { FrostedCard { SettingLine("设备编号", snapshot.deviceId.ifEmpty { "未登记" }); SettingLine("场次", statusLabel(snapshot.session?.text("status").orEmpty())); SettingLine("USB 音频", "请在完整设备页验证"); OutlineButton("打开完整设备页") { controller.openFullActivity() } } }
    }
}

private fun statusLabel(status: String) = when (status) { "starting" -> "正在启动"; "active" -> "运行中"; "paused" -> "已暂停"; "stopping" -> "正在结束"; "ended" -> "已结束"; "ready" -> "待启动"; else -> "未创建场次" }

@Composable
private fun FrostedCard(content: @Composable () -> Unit) { Surface(Modifier.fillMaxWidth(), RoundedCornerShape(24.dp), Color.White.copy(alpha = .72f), border = BorderStroke(1.dp, Color.White.copy(alpha = .84f)), shadowElevation = 4.dp, tonalElevation = 0.dp) { Column(Modifier.padding(18.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) { content() } } }

@Composable
private fun GradientButton(label: String, modifier: Modifier = Modifier, enabled: Boolean = true, onClick: () -> Unit) { Button(onClick = onClick, enabled = enabled, modifier = modifier.fillMaxWidth().height(52.dp).clip(RoundedCornerShape(18.dp)).background(Brush.linearGradient(listOf(PrototypePrimary, PrototypePrimaryEnd)), RoundedCornerShape(18.dp)), shape = RoundedCornerShape(18.dp), colors = ButtonDefaults.buttonColors(containerColor = Color.Transparent, disabledContainerColor = Color.Transparent), elevation = ButtonDefaults.buttonElevation(defaultElevation = 0.dp, pressedElevation = 0.dp)) { Text(label, fontWeight = FontWeight.Bold) } }

@Composable
private fun OutlineButton(label: String, enabled: Boolean = true, danger: Boolean = false, onClick: () -> Unit) { TextButton(onClick = onClick, enabled = enabled, modifier = Modifier.fillMaxWidth().height(48.dp)) { Text(label, color = if (danger) PrototypeDanger else PrototypePrimary, fontWeight = FontWeight.Bold) } }

@Composable
private fun StatusDot(active: Boolean) { Box(Modifier.size(12.dp).clip(RoundedCornerShape(50)).background(if (active) Color(0xFF10B981) else Color(0xFF94A3B8))) }

@Composable
private fun CommentRow(comment: String, time: String) { Row(verticalAlignment = Alignment.Top, horizontalArrangement = Arrangement.spacedBy(10.dp)) { Box(Modifier.size(32.dp).clip(RoundedCornerShape(16.dp)).background(Color(0xFFE0E7FF))); Column(Modifier.weight(1f)) { Text(comment.ifEmpty { "未返回评论内容" }, color = PrototypeInk, fontSize = 14.sp); Text(if (time.isEmpty()) "观众" else time, color = PrototypeMuted, fontSize = 12.sp) } } }

@Composable
private fun ProductRow(item: JSONObject) { val published = item.optInt("published_revision") > 0; Row(verticalAlignment = Alignment.Top, horizontalArrangement = Arrangement.spacedBy(10.dp)) { Box(Modifier.size(32.dp).clip(RoundedCornerShape(12.dp)).background(Color(0xFFE0E7FF)), contentAlignment = Alignment.Center) { Text("货", color = PrototypePrimary, fontWeight = FontWeight.Bold) }; Column(Modifier.weight(1f)) { Text(item.text("product"), color = PrototypeInk, fontWeight = FontWeight.SemiBold); Text("事实已录入 · ${if (published) "已发布" else "草稿"}", color = PrototypeMuted, fontSize = 12.sp) }; Text(if (published) "已发布" else "草稿", color = if (published) PrototypePositive else PrototypeWarning, fontSize = 12.sp) } }

@Composable
private fun SettingLine(label: String, value: String) { Row(Modifier.fillMaxWidth().padding(vertical = 5.dp), verticalAlignment = Alignment.CenterVertically) { Text(label, color = PrototypeMuted, fontSize = 13.sp, modifier = Modifier.weight(1f)); Text(value, color = PrototypeInk, fontSize = 13.sp, fontWeight = FontWeight.Medium) } }
