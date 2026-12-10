package cn.zbzs.liveassistant

import android.widget.EditText
import android.widget.LinearLayout
import org.json.JSONArray
import org.json.JSONObject
import java.util.UUID

/**
 * 商品页：完整对齐网页端五步。
 *
 * 商品事实 → AI 补全知识库 → 确认知识库 → 生成话术(1~50，逐条/一键确认) → 合成语音 → 发布
 *
 * 后端约束（务必保留）：
 * - 写操作要 Idempotency-Key；改商品 / 改知识库 / 发布要 If-Match（缺 428，版本不符 412）。
 * - 生成话术前知识库必须已确认；合成音频前话术必须已确认；发布要求知识库已确认 + 有已确认话术 + 音频段齐全。
 * - `fact` 在数据库层有 200 字符约束，界面按 200 引导。
 */
internal class ProductPage {

    private var rooms: List<JSONObject> = emptyList()
    private var roomId = ""
    private var products: List<JSONObject> = emptyList()
    private var productsLoaded = false

    private var detail: JSONObject? = null
    private var etag: String? = null
    private var tab = TAB_KNOWLEDGE
    private var lines: List<JSONObject> = emptyList()
    private var count = 15
    private var selectedLineId = ""

    private val knowledgeInputs = LinkedHashMap<String, EditText>()

    private var voiceLabel = ""

    fun onConfiguration(rooms: List<JSONObject>, settings: JSONObject?, voiceLabel: String) {
        this.rooms = rooms
        this.voiceLabel = voiceLabel
        val preferred = settings?.text("default_room_id").orEmpty()
        roomId = when {
            rooms.any { it.text("id") == preferred } -> preferred
            rooms.isNotEmpty() -> rooms.first().text("id")
            else -> ""
        }
    }

    /** 登录账号或直播间切换时清理上一账号的商品详情，避免跨账号显示旧数据。 */
    fun reset() {
        roomId = ""
        products = emptyList()
        productsLoaded = false
        detail = null
        etag = null
        lines = emptyList()
        selectedLineId = ""
        knowledgeInputs.clear()
        tab = TAB_KNOWLEDGE
    }

    // ------------------------------------------------------------ 入口

    /** 商品页的请求都是用户主动触发的长耗时操作（AI/TTS 同步阻塞），统一走长超时。 */
    private fun pcall(
        method: String,
        path: String,
        body: JSONObject? = null,
        etag: String? = null,
        idempotencyKey: String? = null,
    ) = AppState.api.call(
        method, path, body = body, etag = etag,
        idempotencyKey = idempotencyKey, longRunning = true,
    )
    fun render(host: MainActivity, body: LinearLayout) {
        knowledgeInputs.clear()
        body.heading("商品")
        body.muted("录入商品事实，AI 补全知识库，生成话术与语音后发布。")

        if (!productsLoaded) {
            productsLoaded = true
            loadProducts(host)
        }

        val current = detail
        if (current == null) {
            createCard(host, body)
            listCard(host, body)
        } else {
            detailCard(host, body, current)
        }
    }

    // ------------------------------------------------------------ 列表

    private fun loadProducts(host: MainActivity) {
        host.request({ pcall("GET", "products?limit=100") }) { reply ->
            products = reply.data.optJSONArray("items").objects()
            productsLoaded = true
            host.succeed("已读取 ${products.size} 个商品")
            host.rerender()
        }
    }

    private fun listCard(host: MainActivity, body: LinearLayout) {
        val card = body.section()
        card.heading("我的商品", 18)
        if (products.isEmpty()) {
            card.muted("还没有商品。")
            card.caption("先在下方录入商品名与卖点。")
            return
        }
        products.forEach { item ->
            card.divider()
            card.muted("${item.text("product")}  ·  ${progressText(item)}")
            card.caption(
                "知识库 ${item.text("knowledge_status")} · 话术 ${
                    item.optInt("narration_confirmed", 0)
                }/${item.optInt("narration_total", 0)} · 音频 ${
                    item.optInt("audio_ready", 0)
                }/${item.optInt("narration_segments", 0)}"
            )
            card.action("打开", primary = false, enabled = !host.isBusy()) {
                openDetail(host, item.text("id"))
            }
        }
        card.action("刷新列表", primary = false, enabled = !host.isBusy()) {
            invalidateProducts()
            productsLoaded = false
            host.rerender()
        }
    }

    private fun invalidateProducts() {
        products = emptyList()
        productsLoaded = false
    }

    private fun progressText(item: JSONObject): String = when {
        item.optInt("published_revision", 0) > 0 -> "已发布 v${item.optInt("published_revision")}"
        item.text("knowledge_status") == "confirmed" -> "知识库已确认"
        item.text("knowledge_status") == "draft" -> "知识库待核对"
        else -> "待补全知识库"
    }

    // ------------------------------------------------------------ 新增

    private fun createCard(host: MainActivity, body: LinearLayout) {
        val card = body.section()
        card.heading("新增商品", 18)
        if (rooms.isEmpty()) {
            card.muted("还没有可用直播间，请先在直播页绑定。")
            return
        }
        if (rooms.size > 1) {
            val labels = rooms.map { it.text("label").ifEmpty { it.text("room_key") } }
            card.selector(labels, rooms.indexOfFirst { it.text("id") == roomId }.coerceAtLeast(0))
                .onItemSelectedListener = host.selectorListener { position ->
                    roomId = rooms[position].text("id")
                }
        } else {
            card.caption("直播间：${rooms.first().text("label")}")
        }
        val name = card.field("商品名", "", "如：轻燃派低温慢煮鸡胸肉")
        val fact = card.field(
            "商品事实 / 卖点", "", "如：每 100g 含 24.5g 蛋白，脂肪 1.8g，单袋 116 大卡",
            lines = 4
        )
        card.caption("建议 200 字以内（服务端存储限制）。")
        val expires = card.field("到期时间（选填）", "", "如：2027-01-01T00:00:00+08:00")
        card.action("创建商品", primary = true, enabled = !host.isBusy()) {
            val nameValue = name.text.toString().trim()
            val factValue = fact.text.toString().trim()
            if (nameValue.isEmpty() || factValue.isEmpty()) {
                host.fail("请填写商品名和商品事实")
                return@action
            }
            if (roomId.isEmpty()) {
                host.fail("请选择直播间")
                return@action
            }
            val payload = JSONObject().apply {
                put("room_id", roomId)
                put("product", nameValue)
                put("fact", factValue)
                expires.text.toString().trim().takeIf { it.isNotEmpty() }?.let { put("expires_at", it) }
            }
            host.request({
                pcall("POST", "products", payload, idempotencyKey = UUID.randomUUID().toString())
            }) { reply ->
                invalidateProducts()
                host.succeed("商品已创建")
                openDetail(host, reply.data.text("id"))
            }
        }
    }

    // ------------------------------------------------------------ 详情

    private fun openDetail(host: MainActivity, id: String) {
        if (id.isEmpty()) return
        host.request({
            val product = pcall("GET", "products/$id")
            val narration = pcall("GET", "products/$id/narration")
            product to narration
        }) { (product, narration) ->
            detail = product.data
            etag = product.etag
            lines = narration.data.optJSONArray("items").objects()
            selectedLineId = lines.firstOrNull()?.text("id").orEmpty()
            tab = TAB_KNOWLEDGE
            host.succeed("已载入 ${product.data.text("product")}")
            host.rerender()
        }
    }

    private fun detailCard(host: MainActivity, body: LinearLayout, current: JSONObject) {
        val card = body.section(strong = true)
        card.heading(current.text("product"), 20)
        card.muted(
            "知识库 ${current.text("knowledge_status")} · 话术 ${
                current.optInt("narration_confirmed", 0)
            }/${current.optInt("narration_total", 0)} · 音频 ${
                current.optInt("audio_ready", 0)
            }/${current.optInt("narration_segments", 0)}"
        )
        if (current.optInt("published_revision", 0) > 0) {
            card.pill("已发布 v${current.optInt("published_revision")}", Palette.SUCCESS)
        }
        card.action("返回商品列表", primary = false, enabled = !host.isBusy()) {
            detail = null
            etag = null
            lines = emptyList()
            invalidateProducts()
            host.rerender()
        }

        card.divider()
        val row = card.row()
        listOf(TAB_KNOWLEDGE to "① 知识库", TAB_NARRATION to "② 话术", TAB_PUBLISH to "③ 发布")
            .forEach { (id, label) ->
                val active = tab == id
                val button = card.button(
                    label,
                    primary = active,
                    enabled = !host.isBusy(),
                ) {
                    tab = id
                    host.rerender()
                }
                row.addView(button, LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f))
            }
        row.layoutParams = LinearLayout.LayoutParams(
            LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT
        ).apply { topMargin = row.context.dp(6) }
        card.addView(row)

        when (tab) {
            TAB_KNOWLEDGE -> knowledgeTab(host, body, current)
            TAB_NARRATION -> narrationTab(host, body, current)
            else -> publishTab(host, body, current)
        }
    }

    // ------------------------------------------------------------ ① 知识库

    private fun knowledgeTab(host: MainActivity, body: LinearLayout, current: JSONObject) {
        val id = current.text("id")
        val card = body.section()
        card.heading("AI 补全知识库", 18)
        card.muted("以当前填写的内容为准做增量补全，只补空字段，不覆盖你已填的内容。")
        val prompt = card.field("补充要求（选填）", "", "如：强调便携与露营场景")
        card.action("AI 补全", primary = true, enabled = !host.isBusy()) {
            val promptValue = prompt.text.toString().trim().ifEmpty { null }
            val knowledgeSnapshot = collectKnowledge()
            host.request({
                pcall(
                    "POST", "products/$id/enrich",
                    JSONObject().apply {
                        put("prompt", promptValue ?: JSONObject.NULL)
                        put("current", knowledgeSnapshot)
                    },
                    idempotencyKey = UUID.randomUUID().toString(),
                )
            }) { reply ->
                detail = reply.data
                etag = reply.etag
                host.succeed("知识库已补全，请逐项核对后确认")
                host.rerender()
            }
        }

        val editor = body.section()
        editor.heading("知识库内容", 18)
        val knowledge = current.optJSONObject("knowledge")
        KNOWLEDGE_FIELDS.forEach { (key, label) ->
            val value = knowledge?.opt(key)
            val text = when (value) {
                is JSONArray -> (0 until value.length()).mapNotNull { value.optString(it) }.joinToString("\n")
                null, JSONObject.NULL -> ""
                else -> value.toString()
            }
            val field = editor.field(
                label,
                text,
                PLACEHOLDERS[key] ?: "",
                lines = if (key in LIST_FIELDS) 3 else 2,
            )
            knowledgeInputs[key] = field
        }

        editor.action("保存草稿", primary = false, enabled = !host.isBusy()) {
            val knowledgeSnapshot = collectKnowledge()
            host.request({
                pcall(
                    "PATCH", "products/$id/knowledge",
                    JSONObject().put("knowledge", knowledgeSnapshot),
                    etag = etag, idempotencyKey = UUID.randomUUID().toString(),
                )
            }) { reply ->
                detail = reply.data
                etag = reply.etag
                host.succeed("知识库草稿已保存")
                host.rerender()
            }
        }
        editor.action("确认知识库", primary = true, enabled = !host.isBusy()) {
            val knowledgeSnapshot = collectKnowledge()
            host.request({
                pcall(
                    "POST", "products/$id/knowledge",
                    JSONObject().put("knowledge", knowledgeSnapshot),
                    idempotencyKey = UUID.randomUUID().toString(),
                )
            }) { reply ->
                detail = reply.data
                etag = reply.etag
                host.succeed("知识库已确认，可以生成话术了")
                host.rerender()
            }
        }
    }

    private fun collectKnowledge(): JSONObject {
        val knowledge = JSONObject()
        KNOWLEDGE_FIELDS.forEach { (key, _) ->
            val text = knowledgeInputs[key]?.text?.toString().orEmpty().trim()
            if (key in LIST_FIELDS) {
                knowledge.put(key, JSONArray(text.split("\n").map { it.trim() }.filter { it.isNotEmpty() }))
            } else {
                knowledge.put(key, text)
            }
        }
        return knowledge
    }

    // ------------------------------------------------------------ ② 话术

    private fun narrationTab(host: MainActivity, body: LinearLayout, current: JSONObject) {
        val id = current.text("id")
        val confirmed = current.text("knowledge_status") == "confirmed"

        val card = body.section()
        card.heading("生成话术", 18)
        if (!confirmed) {
            card.pill("先确认知识库才能生成话术", Palette.WARNING)
            return
        }
        card.caption(
            "语音音色：" + voiceLabel.ifEmpty { "未配置（语音合成会失败）" } +
                " · 由工作区设置决定"
        )
        // 服务端允许 1~50 的任意整数，界面直接提供完整范围，避免只能选择固定档位。
        val options = (1..50).toList()
        card.selector(options.map { "$it 条" }, (count - 1).coerceIn(0, options.lastIndex))
            .onItemSelectedListener = host.selectorListener { position -> count = options[position] }
        card.action("生成话术", primary = true, enabled = !host.isBusy()) {
            host.request({
                pcall(
                    "POST", "products/$id/narration/generate",
                    JSONObject().put("count", count),
                    idempotencyKey = UUID.randomUUID().toString(),
                )
            }) {
                host.succeed("已生成 $count 条话术")
                refreshDetail(host, id)
            }
        }
        card.action("追加生成", primary = false, enabled = !host.isBusy()) {
            host.request({
                pcall(
                    "POST", "products/$id/narration/append",
                    JSONObject().put("count", count),
                    idempotencyKey = UUID.randomUUID().toString(),
                )
            }) {
                host.succeed("已追加话术")
                refreshDetail(host, id)
            }
        }
        card.action("一键确认全部", primary = false, enabled = !host.isBusy() && lines.isNotEmpty()) {
            host.request({
                pcall(
                    "POST", "products/$id/narration/confirm",
                    JSONObject().put("confirm_all", true),
                    idempotencyKey = UUID.randomUUID().toString(),
                )
            }) {
                host.succeed("已确认全部话术，可合成语音")
                refreshDetail(host, id)
            }
        }
        card.action("合成全部语音", primary = false, enabled = !host.isBusy() && lines.any { it.isConfirmed() }) {
            host.request({
                val targets = lines.filter { it.isConfirmed() }
                var failed = 0
                targets.forEach { line ->
                    val result = runCatching {
                        pcall(
                            "POST", "products/$id/narration-lines/${line.text("id")}/audio",
                            JSONObject().put("force", false),
                        )
                    }
                    if (result.isFailure) failed++
                }
                failed
            }) { failed ->
                host.succeed(
                    if (failed == 0) "全部语音已合成"
                    else "有 $failed 条未就绪：多为默认音色的供应商未配置密钥"
                )
                refreshDetail(host, id)
            }
        }

        lines.forEach { line ->
            val lineCard = body.section()
            val status = line.text("status")
            lineCard.muted("#${line.optInt("position")}  " + (line.text("angle").ifEmpty { "未标注角度" }))
            lineCard.pill(
                if (status == "confirmed") "已确认" else "待确认",
                if (status == "confirmed") Palette.SUCCESS else Palette.WARNING
            )
            if (line.optBoolean("audio_ready")) {
                lineCard.pill("音频已就绪", Palette.SUCCESS)
            }
            lineCard.textView(line.text("text"), 14.5f, Palette.INK)
            val lineId = line.text("id")
            if (status != "confirmed") {
                lineCard.action("确认这条", primary = false, enabled = !host.isBusy()) {
                    host.request({
                        pcall(
                            "POST", "products/$id/narration/confirm",
                            JSONObject().put("line_ids", JSONArray().put(lineId)),
                            idempotencyKey = UUID.randomUUID().toString(),
                        )
                    }) {
                        host.succeed("已确认")
                        refreshDetail(host, id)
                    }
                }
            }
            val feedback = lineCard.field("不满意点（选填）", "", "留空则换一种说法")
            lineCard.action("重新生成", primary = false, enabled = !host.isBusy()) {
                val feedbackValue = feedback.text.toString().trim().ifEmpty { null }
                host.request({
                    pcall(
                        "POST", "narration-lines/$lineId/regenerate",
                        JSONObject().put("feedback", feedbackValue ?: JSONObject.NULL),
                        idempotencyKey = UUID.randomUUID().toString(),
                    )
                }) {
                    host.succeed("已按反馈重写，回到待确认")
                    refreshDetail(host, id)
                }
            }
            if (status == "confirmed") {
                lineCard.action("合成这条音频", primary = false, enabled = !host.isBusy()) {
                    host.request({
                        pcall(
                            "POST", "products/$id/narration-lines/$lineId/audio",
                            JSONObject().put("force", line.optBoolean("audio_ready")),
                        )
                    }) { reply ->
                        val ready = reply.data.optBoolean("audio_ready")
                        host.succeed(
                            if (ready) "音频就绪"
                            else "未就绪：请检查工作区默认音色的供应商密钥"
                        )
                        refreshDetail(host, id)
                    }
                }
                lineCard.action("试听", primary = false, enabled = !host.isBusy() && line.optBoolean("audio_ready")) {
                    host.request({ AppState.api.narrationAudio(lineId) }) { bytes ->
                        host.playPcm(bytes)
                        host.succeed("已送到 USB 音频输出")
                    }
                }
            }
        }
    }

    private fun refreshDetail(host: MainActivity, id: String) {
        host.request({
            val product = pcall("GET", "products/$id")
            val narration = pcall("GET", "products/$id/narration")
            product to narration
        }) { (product, narration) ->
            detail = product.data
            etag = product.etag
            lines = narration.data.optJSONArray("items").objects()
            invalidateProducts()
            host.rerender()
        }
    }

    // ------------------------------------------------------------ ③ 发布

    private fun publishTab(host: MainActivity, body: LinearLayout, current: JSONObject) {
        val id = current.text("id")
        val card = body.section()
        card.heading("发布检查", 18)
        val knowledgeOk = current.text("knowledge_status") == "confirmed"
        val narrationOk = current.optInt("narration_total", 0) > 0 &&
            current.optInt("narration_confirmed", 0) >= current.optInt("narration_total", 0)
        val audioOk = current.optInt("narration_segments", 0) > 0 &&
            current.optInt("audio_ready", 0) >= current.optInt("narration_segments", 0)
        listOf(
            "知识库已确认" to knowledgeOk,
            "话术全部确认" to narrationOk,
            "音频段齐全（${current.optInt("audio_ready", 0)}/${current.optInt("narration_segments", 0)}）" to audioOk,
        ).forEach { (label, ok) ->
            card.textView((if (ok) "✓ " else "✗ ") + label, 14f, if (ok) Palette.SUCCESS else Palette.DANGER)
        }
        if (current.optInt("published_revision", 0) > 0) {
            card.pill("已发布 v${current.optInt("published_revision")}，再次发布会更新版本", Palette.WARNING)
        }
        card.action("发布", primary = true, enabled = !host.isBusy() && knowledgeOk && narrationOk && audioOk) {
            host.request({
                pcall(
                    "POST", "products/$id/publish", JSONObject(),
                    etag = etag, idempotencyKey = UUID.randomUUID().toString(),
                )
            }) { reply ->
                val revision = reply.data.optInt("published_revision")
                host.succeed("已发布 v$revision，话术会被解析为 FAQ 并进入讲解池")
                invalidateProducts()
                // publish 的响应不带 narration_total / audio_ready 等进度字段，
                // 必须重新读取详情，否则进度会显示成 0/0。
                refreshDetail(host, id)
            }
        }
    }

    // ------------------------------------------------------------ 小工具

    private fun JSONObject.isConfirmed(): Boolean = text("status") == "confirmed"

    private fun JSONArray?.objects(): List<JSONObject> {
        if (this == null) return emptyList()
        return (0 until length()).mapNotNull { optJSONObject(it) }
    }

    private companion object {
        const val TAB_KNOWLEDGE = "knowledge"
        const val TAB_NARRATION = "narration"
        const val TAB_PUBLISH = "publish"

        val LIST_FIELDS = setOf("selling_points", "objections")

        val KNOWLEDGE_FIELDS = listOf(
            "category" to "类目",
            "brand_origin" to "品牌 / 产地",
            "specs" to "规格参数",
            "selling_points" to "核心卖点（每行一条）",
            "audience_scenes" to "适用人群 / 场景",
            "material" to "材质 / 工艺",
            "usage" to "使用方法 / 步骤",
            "care" to "使用注意",
            "objections" to "常见疑虑与回应（每行一条）",
            "differentiation" to "差异化对比",
        )

        val PLACEHOLDERS = mapOf(
            "category" to "如：低温熟食 / 即食鸡胸肉",
            "brand_origin" to "如：轻燃派，国产",
            "specs" to "如：100g/袋，真空独立包装",
            "selling_points" to "每行一个卖点",
            "audience_scenes" to "如：健身减脂人群、露营",
            "material" to "如：鸡胸肉、黑胡椒",
            "usage" to "如：开袋即食，可微波加热",
            "care" to "如：冷藏保存，开封后尽快食用",
            "objections" to "每行一条疑虑与回应",
            "differentiation" to "如：比同类脂肪更低",
        )
    }
}
