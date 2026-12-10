package cn.zbzs.liveassistant

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.Service
import android.content.Context
import android.content.Intent
import android.graphics.PixelFormat
import android.graphics.Typeface
import android.os.Handler
import android.os.IBinder
import android.os.Looper
import android.provider.Settings
import android.util.TypedValue
import android.view.Gravity
import android.view.MotionEvent
import android.view.View
import android.view.WindowManager
import android.widget.LinearLayout
import android.widget.TextView

/**
 * 后台悬浮状态条：app 退到后台（例如切到抖音）后，在屏幕上保留一个小条，
 * 显示设备通道 / 送音状态，并提供「急停」。
 *
 * 依赖「显示在其他应用上层」权限（SYSTEM_ALERT_WINDOW），由「我的」页引导授权。
 * 只在确实有场次（或设备通道在跑）时由界面唤起，避免常驻占用通知。
 */
internal class OverlayService : Service() {

    private val handler = Handler(Looper.getMainLooper())
    private var windowManager: WindowManager? = null
    private var root: View? = null
    private var statusText: TextView? = null
    private var params: WindowManager.LayoutParams? = null

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onCreate() {
        super.onCreate()
        startForeground(NOTIFICATION_ID, notification())
        if (!canDraw(this)) {
            stopSelf()
            return
        }
        attach()
        handler.post(ticker)
    }

    // 用户点击关闭后不应被系统无条件恢复。下次仍有活动场次或设备通道时，
    // MainActivity 会在退到后台时重新按需启动。
    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int = START_NOT_STICKY

    override fun onDestroy() {
        handler.removeCallbacks(ticker)
        root?.let { view -> runCatching { windowManager?.removeView(view) } }
        root = null
        super.onDestroy()
    }

    // ------------------------------------------------------------ 悬浮视图

    private fun attach() {
        val manager = getSystemService(WindowManager::class.java) ?: return
        windowManager = manager

        val bar = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            setPadding(dp(14), dp(8), dp(10), dp(8))
            background = android.graphics.drawable.GradientDrawable().apply {
                cornerRadius = dp(20).toFloat()
                setColor(0xF01B2340.toInt())
                setStroke(dp(1), 0x33FFFFFF)
            }
            elevation = dp(8).toFloat()
        }

        val status = TextView(this).apply {
            setTextSize(TypedValue.COMPLEX_UNIT_SP, 12.5f)
            setTextColor(0xFFFFFFFF.toInt())
            typeface = Typeface.create("sans-serif", Typeface.BOLD)
        }
        statusText = status
        bar.addView(status, LinearLayout.LayoutParams(
            LinearLayout.LayoutParams.WRAP_CONTENT, LinearLayout.LayoutParams.WRAP_CONTENT
        ).apply { marginEnd = dp(12) })

        bar.addView(action("急停", 0xFFFF7B72.toInt()) {
            PlaybackService.stop()
            update()
        })
        bar.addView(action("×", 0xFFB8C0D9.toInt()) {
            stopSelf()
        })

        val layout = WindowManager.LayoutParams(
            WindowManager.LayoutParams.WRAP_CONTENT,
            WindowManager.LayoutParams.WRAP_CONTENT,
            WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY,
            WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE or
                WindowManager.LayoutParams.FLAG_LAYOUT_NO_LIMITS,
            PixelFormat.TRANSLUCENT,
        ).apply {
            gravity = Gravity.TOP or Gravity.START
            x = dp(24)
            y = dp(160)
        }
        params = layout

        // 拖动
        var startX = 0
        var startY = 0
        var touchX = 0f
        var touchY = 0f
        bar.setOnTouchListener { _, event ->
            when (event.action) {
                MotionEvent.ACTION_DOWN -> {
                    startX = layout.x
                    startY = layout.y
                    touchX = event.rawX
                    touchY = event.rawY
                    false
                }

                MotionEvent.ACTION_MOVE -> {
                    layout.x = startX + (event.rawX - touchX).toInt()
                    layout.y = startY + (event.rawY - touchY).toInt()
                    runCatching { manager.updateViewLayout(bar, layout) }
                    true
                }

                else -> false
            }
        }

        runCatching { manager.addView(bar, layout) }
        root = bar
        update()
    }

    private fun action(label: String, color: Int, onClick: () -> Unit): TextView =
        TextView(this).apply {
            text = label
            setTextSize(TypedValue.COMPLEX_UNIT_SP, 12.5f)
            setTextColor(color)
            typeface = Typeface.create("sans-serif", Typeface.BOLD)
            setPadding(dp(10), dp(5), dp(10), dp(5))
            background = android.graphics.drawable.GradientDrawable().apply {
                cornerRadius = dp(12).toFloat()
                setColor(0x2AFFFFFF)
            }
            isClickable = true
            setOnClickListener { onClick() }
            layoutParams = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.WRAP_CONTENT, LinearLayout.LayoutParams.WRAP_CONTENT
            ).apply { marginEnd = dp(8) }
        }

    // ------------------------------------------------------------ 状态刷新

    private val ticker = object : Runnable {
        override fun run() {
            update()
            handler.postDelayed(this, 1500)
        }
    }

    private fun update() {
        // 设备通道一旦关闭（用户停掉服务、场次结束、进程重启），悬浮条自己也退出
        if (!PlaybackStatus.running && !PlaybackService.channelOpenOrStarting()) {
            stopSelf()
            return
        }
        val text = statusText ?: return
        text.text = when {
            !PlaybackStatus.connected -> "通道未连接"
            PlaybackStatus.armed -> {
                val task = PlaybackStatus.currentTaskStatus.ifEmpty { "空闲" }
                "送音中 · $task"
            }

            else -> "已连接 · 未送音"
        }
    }

    private fun dp(value: Int): Int = (value * resources.displayMetrics.density).toInt()

    // ------------------------------------------------------------ 前台通知

    private fun notification(): Notification {
        val manager = getSystemService(NotificationManager::class.java)
        if (manager.getNotificationChannel(CHANNEL) == null) {
            manager.createNotificationChannel(
                NotificationChannel(CHANNEL, "悬浮状态条", NotificationManager.IMPORTANCE_LOW).apply {
                    setShowBadge(false)
                }
            )
        }
        return Notification.Builder(this, CHANNEL)
            .setSmallIcon(android.R.drawable.ic_media_play)
            .setContentTitle("直播助手悬浮条")
            .setContentText("在屏幕上显示送音状态与急停")
            .setOngoing(true)
            .build()
    }

    companion object {
        private const val NOTIFICATION_ID = 4201
        private const val CHANNEL = "overlay"
        private const val PREFS = "live_assistant"
        private const val KEY_ENABLED = "overlay_enabled"

        fun canDraw(context: Context): Boolean = Settings.canDrawOverlays(context)

        fun enabled(context: Context): Boolean =
            context.getSharedPreferences(PREFS, Context.MODE_PRIVATE).getBoolean(KEY_ENABLED, true)

        fun setEnabled(context: Context, on: Boolean) {
            context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
                .edit().putBoolean(KEY_ENABLED, on).apply()
        }

        fun start(context: Context) {
            if (!enabled(context) || !canDraw(context)) return
            runCatching {
                context.startForegroundService(Intent(context, OverlayService::class.java))
            }
        }

        fun stop(context: Context) {
            runCatching { context.stopService(Intent(context, OverlayService::class.java)) }
        }
    }
}
