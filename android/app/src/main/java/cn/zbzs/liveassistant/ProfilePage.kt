package cn.zbzs.liveassistant

import android.widget.LinearLayout
import org.json.JSONObject

/**
 * 「我的」页：账号与服务有效期、当前配置（音色/模型/房间）、本机设备、
 * 悬浮窗开关与授权、退出登录。
 *
 * 只读展示 + 少量本地开关，所有数据来自登录时已加载的 settings / rooms / user。
 */
internal class ProfilePage {

    fun render(host: MainActivity, body: LinearLayout) {
        body.heading("我的")
        body.muted("账号、服务有效期与本机设备都在这里核对。")

        accountCard(host, body)
        configCard(host, body)
        overlayCard(host, body)
        deviceCard(host, body)
        signOutCard(host, body)
    }

    // ------------------------------------------------------------ 账号

    private fun accountCard(host: MainActivity, body: LinearLayout) {
        val card = body.section()
        val user = host.userJson()
        card.heading("账号", 18)
        if (user == null) {
            card.muted("尚未登录。")
            return
        }
        card.muted(user.text("workspace_name").ifEmpty { "未命名工作区" })
        card.caption("账号：${user.text("username")} · 角色：${roleLabel(user.text("role"))}")
        val status = user.text("status")
        card.pill(
            if (status == "active") "服务中" else statusLabel(status),
            if (status == "active") Palette.SUCCESS else Palette.WARNING
        )
        val validUntil = user.text("valid_until")
        if (validUntil.isNotEmpty()) {
            card.caption("服务有效期至：${validUntil.take(10)}（UTC）")
        }
        val capabilities = user.optJSONArray("capabilities")
        if (capabilities != null && capabilities.length() > 0) {
            val list = (0 until capabilities.length()).mapNotNull { capabilities.optString(it) }
            card.caption("权限：" + list.joinToString(" · "))
        }
    }

    // ------------------------------------------------------------ 当前配置

    private fun configCard(host: MainActivity, body: LinearLayout) {
        val card = body.section()
        card.heading("当前配置", 18)
        val settings = host.settingsJson()
        card.caption("默认音色：" + host.voiceName().ifEmpty { "未配置（语音合成会失败）" })
        val model = settings?.optJSONObject("bound_model")
        card.caption(
            "绑定大模型：" + when {
                model == null -> "未绑定（AI 补全与话术生成不可用）"
                else -> "${model.text("name")}（${model.text("model")}）"
            }
        )
        card.caption("已绑定直播间：${host.roomCount()} 个")
        card.caption("服务地址：" + host.originText().ifEmpty { "未配置" })
        card.caption("应用版本：" + BuildConfig.VERSION_NAME)
    }

    // ------------------------------------------------------------ 悬浮窗

    private fun overlayCard(host: MainActivity, body: LinearLayout) {
        val card = body.section()
        card.heading("后台悬浮状态条", 18)
        card.muted("app 退到后台（例如切到抖音）后，在屏幕上保留送音状态和「急停」。")
        val granted = OverlayService.canDraw(host)
        card.pill(
            when {
                !granted -> "未授权「显示在其他应用上层」"
                OverlayService.enabled(host) -> "已启用 · 退到后台时显示"
                else -> "已关闭"
            },
            when {
                !granted -> Palette.WARNING
                OverlayService.enabled(host) -> Palette.SUCCESS
                else -> Palette.MUTED_TAB
            }
        )
        if (!granted) {
            card.action("去授权", primary = false, enabled = !host.isBusy()) {
                host.openOverlaySettings()
            }
        }
        card.action(
            if (OverlayService.enabled(host)) "关闭悬浮窗" else "开启悬浮窗",
            primary = false,
            enabled = !host.isBusy(),
        ) {
            val next = !OverlayService.enabled(host)
            OverlayService.setEnabled(host, next)
            if (next) {
                if (!granted) {
                    host.fail("请先授权「显示在其他应用上层」")
                } else {
                    // 悬浮条是前台服务，通知权限被拒也能显示，只是通知不可见
                    host.ensureNotifications { OverlayService.start(host) }
                    host.succeed("悬浮窗已开启")
                }
            } else {
                OverlayService.stop(host)
                host.succeed("悬浮窗已关闭")
            }
            host.rerender()
        }
    }

    // ------------------------------------------------------------ 本机设备

    private fun deviceCard(host: MainActivity, body: LinearLayout) {
        val card = body.section()
        card.heading("本机设备", 18)
        card.caption("安装编号：" + host.deviceIdText().ifEmpty { "尚未登记" })
        card.caption("设备名称：" + host.deviceLabel())
        card.muted("换机时需要在新设备上重新登录；旧设备可在网页端停用。")
    }

    // ------------------------------------------------------------ 退出

    private fun signOutCard(host: MainActivity, body: LinearLayout) {
        val card = body.section()
        card.heading("退出登录", 18)
        card.muted("退出会停止本机送音并清除本机登录状态。")
        card.action("退出登录", primary = false, danger = true, enabled = !host.isBusy()) {
            host.signOut()
        }
    }

    // ------------------------------------------------------------ 文案

    private fun roleLabel(role: String): String = when (role) {
        "merchant" -> "商户"
        "platform_admin" -> "平台管理员"
        else -> role.ifEmpty { "未知" }
    }

    private fun statusLabel(status: String): String = when (status) {
        "active" -> "服务中"
        "disabled" -> "已停用"
        "expired" -> "已过期"
        else -> status
    }
}
