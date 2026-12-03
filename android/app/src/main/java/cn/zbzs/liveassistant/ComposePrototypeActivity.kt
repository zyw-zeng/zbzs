package cn.zbzs.liveassistant

import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.matchParentSize
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.FilterChip
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.NavigationBar
import androidx.compose.material3.NavigationBarItem
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Surface
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableFloatStateOf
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

/**
 * Material 3 prototype entry point. It is intentionally isolated from the
 * established API-backed MainActivity so the new interaction model can be
 * reviewed without changing the production scene state machine.
 */
class ComposePrototypeActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContent { LiveAssistantPrototypeApp() }
    }
}

private val PrototypeInk = Color(0xFF0F172A)
private val PrototypeMuted = Color(0xFF64748B)
private val PrototypeCanvas = Color(0xFFF1F5FF)
private val PrototypePrimary = Color(0xFF4F46E5)
private val PrototypePrimaryEnd = Color(0xFF2563EB)
private val PrototypePositive = Color(0xFF0F766E)

@Composable
private fun LiveAssistantPrototypeApp() {
    var loggedIn by rememberSaveable { mutableStateOf(false) }
    AmbientBackground {
        if (!loggedIn) PrototypeLogin(onLogin = { loggedIn = true })
        else PrototypeShell(onLogout = { loggedIn = false })
    }
}

@Composable
private fun AmbientBackground(content: @Composable () -> Unit) {
    Box(modifier = Modifier.fillMaxSize()) {
        Canvas(modifier = Modifier.matchParentSize()) {
            drawRect(PrototypeCanvas, style = Fill)
            drawCircle(
                color = Color(0xFF6366F1).copy(alpha = 0.16f),
                radius = size.maxDimension * 0.48f,
                center = androidx.compose.ui.geometry.Offset(size.width * 0.06f, size.height * 0.04f),
            )
            drawCircle(
                color = Color(0xFF0EA5E9).copy(alpha = 0.13f),
                radius = size.maxDimension * 0.42f,
                center = androidx.compose.ui.geometry.Offset(size.width * 0.96f, size.height * 0.64f),
            )
        }
        content()
    }
}

@Composable
private fun PrototypeLogin(onLogin: () -> Unit) {
    var username by rememberSaveable { mutableStateOf("") }
    var password by rememberSaveable { mutableStateOf("") }
    LazyColumn(
        modifier = Modifier.fillMaxSize().padding(horizontal = 22.dp).navigationBarsPadding(),
        contentPadding = androidx.compose.foundation.layout.PaddingValues(top = 56.dp, bottom = 32.dp),
        verticalArrangement = Arrangement.spacedBy(16.dp),
    ) {
        item {
            Text("直播助手", color = PrototypeInk, fontSize = 34.sp, fontWeight = FontWeight.Bold)
            Spacer(Modifier.height(8.dp))
            Text("登录后只处理现场需要的动作。", color = PrototypeMuted, fontSize = 15.sp)
        }
        item {
            FrostedCard {
                Text("商户账号", color = PrototypeInk, fontWeight = FontWeight.SemiBold, fontSize = 20.sp)
                Spacer(Modifier.height(14.dp))
                OutlinedTextField(
                    value = username,
                    onValueChange = { username = it },
                    modifier = Modifier.fillMaxWidth(),
                    singleLine = true,
                    label = { Text("账号") },
                    placeholder = { Text("输入商户账号") },
                    shape = RoundedCornerShape(14.dp),
                )
                Spacer(Modifier.height(10.dp))
                OutlinedTextField(
                    value = password,
                    onValueChange = { password = it },
                    modifier = Modifier.fillMaxWidth(),
                    singleLine = true,
                    label = { Text("密码") },
                    placeholder = { Text("输入登录密码") },
                    visualTransformation = PasswordVisualTransformation(),
                    shape = RoundedCornerShape(14.dp),
                )
                Spacer(Modifier.height(16.dp))
                GradientButton(label = "登录并进入工作台", enabled = username.isNotBlank() && password.isNotBlank(), onClick = onLogin)
                TextButton(onClick = {}) { Text("先查看离线 USB 自检说明", color = PrototypePrimary) }
            }
        }
        item {
            Text("新版界面原型 · 不会修改真实直播状态", color = PrototypeMuted, fontSize = 12.sp)
        }
    }
}

@Composable
private fun PrototypeShell(onLogout: () -> Unit) {
    var tab by rememberSaveable { mutableIntStateOf(0) }
    var showDevice by rememberSaveable { mutableStateOf(false) }
    val tabs = listOf("直播", "内容", "我的")
    Scaffold(
        containerColor = Color.Transparent,
        bottomBar = {
            NavigationBar(
                modifier = Modifier.navigationBarsPadding().padding(horizontal = 14.dp, vertical = 8.dp)
                    .clip(RoundedCornerShape(24.dp)),
                containerColor = Color.White.copy(alpha = 0.78f),
                tonalElevation = 0.dp,
            ) {
                tabs.forEachIndexed { index, label ->
                    NavigationBarItem(
                        selected = tab == index,
                        onClick = { tab = index },
                        icon = { Text(if (index == 0) "●" else "○", fontSize = 16.sp) },
                        label = { Text(label) },
                    )
                }
            }
        },
    ) { padding ->
        when {
            showDevice -> PrototypeDevice(modifier = Modifier.padding(padding), onBack = { showDevice = false })
            tab == 0 -> PrototypeLive(modifier = Modifier.padding(padding), onOpenDevice = { showDevice = true })
            tab == 1 -> PrototypeContent(modifier = Modifier.padding(padding))
            else -> PrototypeAccount(modifier = Modifier.padding(padding), onLogout = onLogout)
        }
    }
}

@Composable
private fun PrototypeLive(modifier: Modifier = Modifier, onOpenDevice: () -> Unit = {}) {
    var running by rememberSaveable { mutableStateOf(false) }
    var automation by rememberSaveable { mutableStateOf(true) }
    val comments = listOf("这个怎么安装？", "有更小的尺寸吗？", "可以发一下参数吗？")
    LazyColumn(
        modifier = modifier.fillMaxSize().padding(horizontal = 18.dp),
        contentPadding = androidx.compose.foundation.layout.PaddingValues(top = 28.dp, bottom = 24.dp),
        verticalArrangement = Arrangement.spacedBy(14.dp),
    ) {
        item {
            Text("直播工作台", color = PrototypeInk, fontSize = 30.sp, fontWeight = FontWeight.Bold)
            Text("今天 14:32 · 深圳租房丹丹", color = PrototypeMuted, fontSize = 13.sp)
        }
        item {
            FrostedCard {
                Text("预检摘要", color = PrototypeInk, fontWeight = FontWeight.Bold, fontSize = 18.sp)
                Spacer(Modifier.height(8.dp))
                SettingLine("房间授权", "已授权")
                SettingLine("评论源", "已连接")
                SettingLine("音色", "已分配")
                SettingLine("USB 音频", "已就绪")
            }
        }
        item {
            FrostedCard {
                Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                    StatusDot(active = running)
                    Column(Modifier.weight(1f)) {
                        Text(if (running) "助播运行中" else "等待开始", color = PrototypeInk, fontWeight = FontWeight.Bold, fontSize = 20.sp)
                        Text(if (running) "评论源已连接 · USB 已就绪" else "完成检查后再开始送音", color = PrototypeMuted, fontSize = 13.sp)
                    }
                    Text(if (running) "LIVE" else "READY", color = if (running) PrototypePositive else PrototypePrimary, fontWeight = FontWeight.Bold, fontSize = 12.sp)
                }
                Spacer(Modifier.height(16.dp))
                GradientButton(label = if (running) "暂停助播" else "准备并启动助播", onClick = { running = !running })
                Spacer(Modifier.height(10.dp))
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Text("工作流自动处理", color = PrototypeInk, modifier = Modifier.weight(1f))
                    Switch(checked = automation, onCheckedChange = { automation = it })
                }
            }
        }
        item {
            FrostedCard {
                TextButton(onClick = onOpenDevice, modifier = Modifier.fillMaxWidth()) {
                    Text("检查 USB 音频设备", color = PrototypePrimary)
                }
            }
        }
        item {
            FrostedCard {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Text("最近弹幕", color = PrototypeInk, fontWeight = FontWeight.Bold, fontSize = 18.sp, modifier = Modifier.weight(1f))
                    Text("实时", color = PrototypePositive, fontSize = 12.sp)
                }
                Spacer(Modifier.height(10.dp))
                comments.forEachIndexed { index, comment ->
                    if (index > 0) Spacer(Modifier.height(10.dp))
                    CommentRow(comment = comment, time = "14:${31 - index}")
                }
            }
        }
        item {
            FrostedCard {
                Text("播报设置", color = PrototypeInk, fontWeight = FontWeight.Bold, fontSize = 18.sp)
                Spacer(Modifier.height(10.dp))
                SettingLine("工作流", "温和导购 · 已启用")
                SettingLine("音色", "清晰女声 · CosyVoice")
                SettingLine("回复规则", "优先回答已发布问答")
            }
        }
    }
}

@Composable
private fun PrototypeContent(modifier: Modifier = Modifier) {
    var productName by rememberSaveable { mutableStateOf("") }
    var fact by rememberSaveable { mutableStateOf("") }
    LazyColumn(
        modifier = modifier.fillMaxSize().padding(horizontal = 18.dp),
        contentPadding = androidx.compose.foundation.layout.PaddingValues(top = 28.dp, bottom = 24.dp),
        verticalArrangement = Arrangement.spacedBy(14.dp),
    ) {
        item {
            Text("内容", color = PrototypeInk, fontSize = 30.sp, fontWeight = FontWeight.Bold)
            Text("录入商品事实，自动生成知识库与讲解话术", color = PrototypeMuted, fontSize = 13.sp)
        }
        item {
            FrostedCard {
                Text("录入商品事实", color = PrototypeInk, fontWeight = FontWeight.Bold, fontSize = 18.sp)
                Spacer(Modifier.height(10.dp))
                OutlinedTextField(
                    value = productName, onValueChange = { productName = it },
                    label = { Text("商品名") }, modifier = Modifier.fillMaxWidth(), singleLine = true,
                )
                Spacer(Modifier.height(10.dp))
                OutlinedTextField(
                    value = fact, onValueChange = { fact = it },
                    label = { Text("商品事实 / 卖点") }, modifier = Modifier.fillMaxWidth(), minLines = 3,
                )
                Spacer(Modifier.height(12.dp))
                GradientButton(label = "发布并生成话术", onClick = { productName = ""; fact = "" })
            }
        }
        item {
            FrostedCard {
                Text("我的商品", color = PrototypeInk, fontWeight = FontWeight.Bold, fontSize = 18.sp)
                Spacer(Modifier.height(8.dp))
                Text("暂无商品。录入商品事实后自动生成知识库与 15 条讲解话术。", color = PrototypeMuted, fontSize = 13.sp)
            }
        }
        item {
            FrostedCard {
                Text("空闲讲解", color = PrototypeInk, fontWeight = FontWeight.Bold, fontSize = 18.sp)
                Spacer(Modifier.height(4.dp))
                Text("讲解话术由商品事实自动生成 · 每商品 15 条随机播放", color = PrototypeMuted, fontSize = 13.sp)
            }
        }
    }
}

@Composable
private fun PrototypeDevice(modifier: Modifier = Modifier, onBack: () -> Unit = {}) {
    var connected by rememberSaveable { mutableStateOf(true) }
    LazyColumn(
        modifier = modifier.fillMaxSize().padding(horizontal = 18.dp),
        contentPadding = androidx.compose.foundation.layout.PaddingValues(top = 28.dp, bottom = 24.dp),
        verticalArrangement = Arrangement.spacedBy(14.dp),
    ) {
        item {
            TextButton(onClick = onBack) { Text("← 返回直播", color = PrototypePrimary) }
            Text("设备", color = PrototypeInk, fontSize = 30.sp, fontWeight = FontWeight.Bold)
            Text("连接手机与 USB 音频设备", color = PrototypeMuted, fontSize = 13.sp)
        }
        item {
            FrostedCard {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Text("Android 直播设备", color = PrototypeInk, fontWeight = FontWeight.Bold, fontSize = 18.sp, modifier = Modifier.weight(1f))
                    StatusDot(active = connected)
                }
                Spacer(Modifier.height(10.dp))
                SettingLine("网络", "局域网 · 192.168.1.20")
                SettingLine("USB 音频", if (connected) "已验证 · 48 kHz" else "待验证")
                SettingLine("设备心跳", if (connected) "刚刚" else "已断开")
                Spacer(Modifier.height(14.dp))
                GradientButton(label = if (connected) "断开设备" else "连接设备", onClick = { connected = !connected })
            }
        }
        item {
            FrostedCard {
                Text("现场检查", color = PrototypeInk, fontWeight = FontWeight.Bold, fontSize = 18.sp)
                Spacer(Modifier.height(10.dp))
                listOf("评论源接入", "USB 麦克风回送", "播报音色", "通知栏急停").forEach { item ->
                    SettingLine(item, "已通过")
                }
                Spacer(Modifier.height(10.dp))
                TextButton(onClick = {}) { Text("重新检查", color = PrototypePrimary) }
            }
        }
    }
}

@Composable
private fun PrototypeAccount(modifier: Modifier = Modifier, onLogout: () -> Unit) {
    LazyColumn(
        modifier = modifier.fillMaxSize().padding(horizontal = 18.dp),
        contentPadding = androidx.compose.foundation.layout.PaddingValues(top = 28.dp, bottom = 24.dp),
        verticalArrangement = Arrangement.spacedBy(14.dp),
    ) {
        item {
            Text("我的", color = PrototypeInk, fontSize = 30.sp, fontWeight = FontWeight.Bold)
            Text("商户工作区与使用概览", color = PrototypeMuted, fontSize = 13.sp)
        }
        item {
            FrostedCard {
                Text("深圳租房丹丹", color = PrototypeInk, fontWeight = FontWeight.Bold, fontSize = 20.sp)
                Text("商户账号 · 资格有效至 2027-01-31", color = PrototypeMuted, fontSize = 13.sp)
                Spacer(Modifier.height(12.dp))
                HorizontalDivider(color = Color.White.copy(alpha = .72f))
                Spacer(Modifier.height(12.dp))
                Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                    Metric("本月场次", "18")
                    Metric("已播回复", "326")
                    Metric("平均时延", "1.8s")
                }
            }
        }
        item {
            FrostedCard {
                SettingLine("默认房间", "深圳租房丹丹")
                SettingLine("工作流", "温和导购")
                SettingLine("默认音色", "清晰女声")
                TextButton(onClick = {}) { Text("打开网页数据端", color = PrototypePrimary) }
                TextButton(onClick = onLogout) { Text("退出当前账号", color = Color(0xFFB42318)) }
            }
        }
    }
}

@Composable
private fun FrostedCard(content: @Composable () -> Unit) {
    Surface(
        modifier = Modifier.fillMaxWidth(),
        shape = RoundedCornerShape(24.dp),
        color = Color.White.copy(alpha = 0.72f),
        border = BorderStroke(1.dp, Color.White.copy(alpha = 0.84f)),
        shadowElevation = 4.dp,
        tonalElevation = 0.dp,
    ) {
        Column(modifier = Modifier.padding(18.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) { content() }
    }
}

@Composable
private fun GradientButton(label: String, modifier: Modifier = Modifier, enabled: Boolean = true, onClick: () -> Unit) {
    Button(
        onClick = onClick,
        enabled = enabled,
        modifier = modifier.fillMaxWidth().height(52.dp).clip(RoundedCornerShape(18.dp))
            .background(Brush.linearGradient(listOf(PrototypePrimary, PrototypePrimaryEnd)), RoundedCornerShape(18.dp)),
        shape = RoundedCornerShape(18.dp),
        colors = ButtonDefaults.buttonColors(containerColor = Color.Transparent, disabledContainerColor = Color.Transparent),
        elevation = ButtonDefaults.buttonElevation(defaultElevation = 0.dp, pressedElevation = 0.dp),
    ) { Text(label, fontWeight = FontWeight.Bold) }
}

@Composable
private fun StatusDot(active: Boolean) {
    Box(
        modifier = Modifier.size(12.dp).clip(RoundedCornerShape(50)).background(if (active) Color(0xFF10B981) else Color(0xFF94A3B8)),
    )
}

@Composable
private fun CommentRow(comment: String, time: String) {
    Row(verticalAlignment = Alignment.Top, horizontalArrangement = Arrangement.spacedBy(10.dp)) {
        Box(modifier = Modifier.size(32.dp).clip(RoundedCornerShape(16.dp)).background(Color(0xFFE0E7FF)))
        Column(Modifier.weight(1f)) {
            Text(comment, color = PrototypeInk, fontSize = 14.sp)
            Text("观众 · $time", color = PrototypeMuted, fontSize = 12.sp)
        }
        Text("已处理", color = PrototypePositive, fontSize = 12.sp)
    }
}

@Composable
private fun SettingLine(label: String, value: String) {
    Row(modifier = Modifier.fillMaxWidth().padding(vertical = 5.dp), verticalAlignment = Alignment.CenterVertically) {
        Text(label, color = PrototypeMuted, fontSize = 13.sp, modifier = Modifier.weight(1f))
        Text(value, color = PrototypeInk, fontSize = 13.sp, fontWeight = FontWeight.Medium)
    }
}

@Composable
private fun Metric(label: String, value: String) {
    Column(Modifier.weight(1f)) {
        Text(value, color = PrototypeInk, fontSize = 20.sp, fontWeight = FontWeight.Bold)
        Text(label, color = PrototypeMuted, fontSize = 12.sp)
    }
}
