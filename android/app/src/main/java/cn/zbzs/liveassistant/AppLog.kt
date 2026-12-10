package cn.zbzs.liveassistant

import android.util.Log

/**
 * 调试期日志：只在 debug 构建输出，统一用 TAG [TAG]，
 * 在 Android Studio 的 Logcat 里用 `tag:LiveAssistant` 或 `package:mine -tag:AutofillManager` 过滤即可。
 *
 * 生产包（release）不会输出任何业务日志，避免把地址、响应内容写进用户手机日志。
 */
internal object AppLog {
    const val TAG = "LiveAssistant"

    /** release 构建为 false，调用处可先用它包一层，避免无谓的字符串拼接。 */
    val enabled: Boolean = BuildConfig.DEBUG

    fun d(message: String) {
        if (enabled) Log.d(TAG, message)
    }

    fun w(message: String) {
        if (enabled) Log.w(TAG, message)
    }

    fun e(message: String, error: Throwable? = null) {
        if (enabled) Log.e(TAG, message, error)
    }

    private val secretPattern = Regex(
        "\"(access_token|refresh_token|device_token|token|password|current_password|new_password)\"\\s*:\\s*\"[^\"]*\""
    )

    /** 把响应体里的令牌、密码字段打码后再写日志。 */
    fun redact(text: String): String =
        if (text.isEmpty()) text else secretPattern.replace(text, "\"\$1\":\"***\"")
}
